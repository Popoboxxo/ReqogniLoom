"""Generate ``docs/FEATURE_CATALOG.md`` from the canonical registries.

The catalog answers one question for an agent: *"does this function, artifact
type, endpoint or tool actually exist?"* — and it answers it in a form that a
script can re-derive, so it cannot rot into a hand-maintained wish list.

Why generated
-------------
Every row on the page is either

* **derived** from a registry in this repository, or
* an **authored mapping** (which registry entries belong to which function
  area) whose every reference is **resolved against that registry** at
  generation time.

Nothing is asserted that this module cannot point at. A reference that does not
resolve is a hard error, not a warning — the same rule
``scripts/generate_mcp_surface_table.py`` and ``scripts/generate_doc_counts.py``
follow.

Canonical sources
-----------------
============================== ===============================================
Source                          Supplies
============================== ===============================================
``backend/workflow/item_types``  workflow item types and their preset keys
``backend/persistence/artifact_backing``  which types own a backing Artifact
``backend/rest_api/urls.py``     router collections + explicitly declared routes
``backend/reqogniloom/urls.py``  service/transport endpoints
``docs/agent-templates/tool-manifest.json``  every MCP tool group and tool
``frontend/src/components/NavigationShell/NavigationShell.tsx``  UI routes
============================== ===============================================

Completeness is enforced, not promised: every router collection and every MCP
tool group in the manifest must be referenced by at least one row, otherwise
generation fails. A new resource or tool group therefore cannot appear silently
undocumented.

Usage
-----
``python3 scripts/generate_feature_catalog.py --write``
    Rewrite ``docs/FEATURE_CATALOG.md``.
``python3 scripts/generate_feature_catalog.py --check``
    Verify only (the default). Exit 1 when the page is stale or a reference
    does not resolve. Never writes — a CI step that forgot its flag must not
    silently repair the drift it exists to catch.

The guard is ``scripts/tests/test_feature_catalog_drift.py`` (CI job
``agent-templates-test``, which collects the explicit ``scripts/tests`` list in
``.github/workflows/ci.yml``). It compares the *written* page against a fresh
render and never rewrites it.

Deliberately out of scope
-------------------------
ViewSet ``@action(detail=...)`` routes are **not** enumerated: they are declared
on the view class, not in the URLconf, and deriving them statically means
resolving mixin inheritance — a wrong rendering would be worse than an honest
gap. The authoritative runtime list is the generated OpenAPI document
(``GET /api/v1/schema/`` or ``/openapi.json``). See §7 of the page.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping, Sequence

# scripts/generate_feature_catalog.py -> parents[1] is the repository root.
REPO_ROOT = Path(__file__).resolve().parents[1]

ITEM_TYPES_REL = Path("backend") / "workflow" / "item_types.py"
ARTIFACT_BACKING_REL = Path("backend") / "persistence" / "artifact_backing.py"
REST_URLS_REL = Path("backend") / "rest_api" / "urls.py"
SERVICE_URLS_REL = Path("backend") / "reqogniloom" / "urls.py"
MANIFEST_REL = Path("docs") / "agent-templates" / "tool-manifest.json"
FRONTEND_ROUTES_REL = (
    Path("frontend") / "src" / "components" / "NavigationShell" / "NavigationShell.tsx"
)
CATALOG_REL = Path("docs") / "FEATURE_CATALOG.md"

#: Mount point of the REST API (``reqogniloom/urls.py`` includes ``rest_api.urls``
#: under it), so a URLconf entry ``"requirements/"`` is ``/api/v1/requirements/``.
API_PREFIX = "/api/v1"

#: Router paths that exist only as backward-compatible spellings of another
#: registration (``#1177`` aliases). Declared here instead of being documented
#: as separate resources; the alias set is asserted against the URLconf, so a
#: new alias or a new resource fails generation until it is classified.
REST_ALIASES: dict[str, str] = {
    "testcases": "test-cases",
    "tracelinks": "trace-links",
    "maingoals": "main-goals",
    "changerequests": "change-requests",
    "testruns": "test-runs",
}

_CONVERTER_RE = re.compile(r"<(?:\w+:)?(?P<name>\w+)>")
_BRACED_RE = re.compile(r"\{[^}]*\}")
_ROUTER_RE = re.compile(
    r'^\s*router\.register\(\s*r"(?P<path>[a-z0-9\-]+)"\s*,\s*(?P<view>\w+)',
    re.MULTILINE,
)
_PATH_RE = re.compile(r'^\s*path\(\s*"(?P<route>[^"]*)"', re.MULTILINE)
#: The handler is the first ``X.as_view()`` / ``include(...)`` after the route.
#: Matched separately because urls.py puts explanatory comments between the two
#: (``reviews/pending/`` does), which a single "route, view" regex would drop.
_VIEW_AFTER_RE = re.compile(
    r"(?:(?P<view>\w+)\.as_view|(?P<include>include)\(|(?P<raw>\w+\.site\.urls))"
)
_FRONTEND_ROUTE_RE = re.compile(r'<Route\b[^>]{0,300}?\bpath="(?P<path>[^"]+)"')
_WORKFLOW_BLOCK_RE = re.compile(
    r"^WORKFLOW_ITEM_TYPES\b[^=\n]*=\s*\((.*?)^\)", re.S | re.MULTILINE
)
_PRESET_ENTRY_RE = re.compile(r'\(\s*"(?P<item>[A-Za-z]+)"\s*,\s*"(?P<preset>[a-z_]+)"\s*\)')
_TIER_BLOCK_RE = re.compile(
    r"^TIER_DRIVEN_ITEM_TYPES\b[^=\n]*=\s*\((.*?)\)", re.S | re.MULTILINE
)
_QUOTED_RE = re.compile(r'"(?P<value>[A-Za-z]+)"')
_ARTIFACT_MODELS_RE = re.compile(
    r"^ARTIFACT_TYPE_MODELS\b[^=\n]*=\s*\{(.*?)^\}", re.S | re.MULTILINE
)
_ARTIFACT_MODEL_ENTRY_RE = re.compile(
    r'"(?P<type>[A-Za-z]+)"\s*:\s*\(\s*"(?P<app>[a-z_]+)"\s*,\s*"(?P<model>[A-Za-z]+)"\s*\)'
)


class CatalogError(RuntimeError):
    """A reference in the catalog does not resolve, or coverage is incomplete."""


# ---------------------------------------------------------------------------
# Source parsing — every helper is stdlib-only so the CI job needs no Django.
# ---------------------------------------------------------------------------
def _read(rel_path: Path) -> str:
    return (REPO_ROOT / rel_path).read_text(encoding="utf-8")


def parse_workflow_item_types(text: str) -> tuple[tuple[str, str], ...]:
    """Return ``((item_type, preset_key), ...)`` from ``item_types.py``."""
    block = _WORKFLOW_BLOCK_RE.search(text)
    if block is None:
        raise CatalogError(f"{ITEM_TYPES_REL.as_posix()} has no WORKFLOW_ITEM_TYPES block")
    return tuple(
        (match.group("item"), match.group("preset"))
        for match in _PRESET_ENTRY_RE.finditer(block.group(1))
    )


def parse_tier_driven_item_types(text: str) -> tuple[str, ...]:
    """Return the item types whose preset is the workspace's rigor tier."""
    block = _TIER_BLOCK_RE.search(text)
    if block is None:
        raise CatalogError(
            f"{ITEM_TYPES_REL.as_posix()} has no TIER_DRIVEN_ITEM_TYPES block"
        )
    return tuple(match.group("value") for match in _QUOTED_RE.finditer(block.group(1)))


def parse_artifact_backed_types(text: str) -> dict[str, tuple[str, str]]:
    """Return ``{artifact_type: (app_label, model)}`` from ``artifact_backing.py``."""
    block = _ARTIFACT_MODELS_RE.search(text)
    if block is None:
        raise CatalogError(
            f"{ARTIFACT_BACKING_REL.as_posix()} has no ARTIFACT_TYPE_MODELS block"
        )
    return {
        match.group("type"): (match.group("app"), match.group("model"))
        for match in _ARTIFACT_MODEL_ENTRY_RE.finditer(block.group(1))
    }


def display_route(template: str) -> str:
    """Render path converters as ``{name}``: ``<uuid:pk>`` -> ``{pk}``."""
    return _CONVERTER_RE.sub(lambda match: "{" + match.group("name") + "}", template)


def route_key(template: str) -> str:
    """Collapse path converters to ``{}`` so two spellings compare equal.

    Collapses *both* spellings: the Django converter form the URLconf uses
    (``<uuid:pk>``) and the brace form the catalog writes (``{pk}``). Without
    the second pass a declared ``/requirements/{pk}/history/`` could never match
    its URLconf entry.
    """
    return _BRACED_RE.sub("{}", _CONVERTER_RE.sub("{}", template))


@dataclass(frozen=True)
class RestEntry:
    """One entry of ``backend/rest_api/urls.py``."""

    template: str  # as declared, converters intact
    view: str
    kind: str  # "router" | "alias" | "path"

    @property
    def path(self) -> str:
        """Absolute path, e.g. ``/api/v1/requirements/``."""
        return API_PREFIX + "/" + self.template if self.template else API_PREFIX + "/"

    @property
    def display(self) -> str:
        """Absolute path with converters as ``{name}`` — what §5 renders."""
        return API_PREFIX + "/" + display_route(self.template) if self.template else (
            API_PREFIX + "/"
        )


def _handler_after(text: str, offset: int) -> str:
    """Return the handler named after a ``path("...")`` route, best effort."""
    match = _VIEW_AFTER_RE.search(text, offset, offset + 600)
    if match is None:
        return "?"
    return match.group("view") or match.group("include") or match.group("raw") or "?"


def parse_rest_entries(text: str) -> tuple[RestEntry, ...]:
    """Return every router registration and explicitly declared route, in order."""
    entries: list[RestEntry] = []
    for match in _ROUTER_RE.finditer(text):
        name = match.group("path")
        kind = "alias" if name in REST_ALIASES else "router"
        entries.append(RestEntry(template=name + "/", view=match.group("view"), kind=kind))
    for match in _PATH_RE.finditer(text):
        route = match.group("route")
        if route == "":
            # ``path("", include(router.urls))`` — the router mount itself.
            continue
        entries.append(
            RestEntry(
                template=route,
                view=_handler_after(text, match.end()),
                kind="path",
            )
        )
    return tuple(entries)


def parse_service_endpoints(text: str) -> tuple[tuple[str, str], ...]:
    """Return ``((path, view), ...)`` for the top-level service URLconf."""
    return tuple(
        ("/" + match.group("route"), _handler_after(text, match.end()))
        for match in _PATH_RE.finditer(text)
        if match.group("route")
    )


def parse_frontend_routes(text: str) -> tuple[str, ...]:
    """Return the shell's route table, list-detail suffixes collapsed.

    ``/requirements/:id`` and ``/requirements`` are the same page, so the
    ``:param`` segments are dropped and the result deduplicated.
    """
    routes = {
        re.sub(r"/:[A-Za-z_]+", "", match.group("path")) or "/"
        for match in _FRONTEND_ROUTE_RE.finditer(text)
    }
    return tuple(sorted(routes))


def load_manifest(path: Path | None = None) -> dict:
    """Read the canonical MCP tool manifest."""
    target = path or (REPO_ROOT / MANIFEST_REL)
    return json.loads(target.read_text(encoding="utf-8"))


def group_tools(manifest: Mapping[str, object]) -> dict[str, list[str]]:
    """Return ``{prefix: [tool_name, ...]}`` with both sides sorted."""
    groups: dict[str, list[str]] = {}
    for tool in manifest["tools"]:  # type: ignore[index]
        name = tool["name"]
        prefix, _, _rest = name.partition(".")
        groups.setdefault(prefix, []).append(name)
    for names in groups.values():
        names.sort()
    return groups


# ---------------------------------------------------------------------------
# Authored mapping — the only content this module does not derive.
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class EntityRow:
    """One row of the artifact/entity table (§3)."""

    entity: str
    rest: str  # collection path, validated against the URLconf
    mcp_prefix: str  # "" = no MCP surface
    note: str = ""


@dataclass(frozen=True)
class FunctionRow:
    """One row of a function area (§4)."""

    fid: str
    name: str
    does: str
    rest: tuple[str, ...] = ()
    mcp: tuple[str, ...] = ()
    ui: tuple[str, ...] = ()
    checks: tuple[str, ...] = ()


@dataclass(frozen=True)
class FunctionArea:
    """A domain grouping of function rows."""

    key: str
    title: str
    rows: tuple[FunctionRow, ...]


ENTITY_ROWS: tuple[EntityRow, ...] = (
    EntityRow("Artifact", "/api/v1/artifacts/", "artifact", "generic artifact row behind every specialized table"),
    EntityRow("Requirement", "/api/v1/requirements/", "requirement", "V-model cascade level is derived, not stored"),
    EntityRow("StakeholderNeed", "/api/v1/needs/", "needs", "also mounted under a workspace"),
    EntityRow("ArchitectureElement", "/api/v1/architecture/", "architecture", "single-root tree, ordered"),
    EntityRow("TestCase", "/api/v1/test-cases/", "test", "shares the `test` group with TestRun"),
    EntityRow("TestRun", "/api/v1/test-runs/", "test", "four-phase lifecycle, aggregate status"),
    EntityRow("TestPlan", "/api/v1/test-plans/", "test_plan", "ISTQB CTAL-TM test strategy"),
    EntityRow("Adr", "/api/v1/adrs/", "adr", ""),
    EntityRow("Risk", "/api/v1/risks/", "risk", ""),
    EntityRow("Issue", "/api/v1/issues/", "issue", ""),
    EntityRow("Goal", "/api/v1/goals/", "goal", "lineage-versioned, immutable versions"),
    EntityRow("MainGoal", "/api/v1/main-goals/", "main_goal", "aggregates approved goals"),
    EntityRow("Document", "/api/v1/documents/", "document", "freeze on release state"),
    EntityRow("WorkItem", "/api/v1/work-items/", "work_item", "state-bearing node inside a document"),
    EntityRow("Diagram", "/api/v1/diagrams/", "diagram", "immutable version per update"),
    EntityRow("Icd", "/api/v1/icds/", "icd", "contract revisions + parameters"),
    EntityRow("GlossaryTerm", "/api/v1/glossary/", "glossary", "referenced by version-pinned tokens"),
    EntityRow("ChangeRequest", "/api/v1/change-requests/", "change_request", "CCB approval workflow"),
    EntityRow("Interview", "/api/v1/interviews/", "interview", "structured elicitation sessions"),
    EntityRow("Milestone", "/api/v1/milestones/", "milestone", "planned review; hard delete"),
    EntityRow("TraceLink", "/api/v1/trace-links/", "traceability", "20 built-in types, tenant-extensible"),
    EntityRow("Baseline", "/api/v1/baselines/", "baseline", "document / project / global scope"),
    EntityRow("Comment", "/api/v1/comments/", "comment", "artifact comments"),
    EntityRow("Notification", "/api/v1/notifications/", "", "no MCP counterpart by design"),
    EntityRow("Suggestion", "/api/v1/suggestions/", "suggestion", "durable proposal inbox"),
    EntityRow("SavedView", "/api/v1/saved-views/", "saved_view", "stored table view + apply"),
    EntityRow("Group", "/api/v1/groups/", "group", "ordered visual requirement group"),
    EntityRow("Workspace", "/api/v1/workspaces/", "workspace", "tenancy/config boundary"),
    EntityRow("WorkflowDefinition", "/api/v1/workflows/", "workflow_default", "per-workspace state machine"),
    EntityRow("ApiKey", "/api/v1/api-keys/", "", "credential for REST and MCP"),
)

FUNCTION_AREAS: tuple[FunctionArea, ...] = (
    FunctionArea(
        "A1",
        "Requirements & Needs",
        (
            FunctionRow(
                "RQ-01",
                "Requirement lifecycle & versioning",
                "CRUD, workflow state, optimistic locking, field diff and revision history for requirements.",
                ("/api/v1/requirements/", "/api/v1/requirements/{pk}/history/",
                 "/api/v1/requirements/{requirement_id}/release/"),
                ("requirement",),
                ("/requirements",),
                ("backend/rest_api/tests/test_requirement_viewset_rest.py",
                 "backend/application/tests/test_requirement_service.py",
                 "backend/mcp_server/tests/test_requirements_tool_group_dispatch.py"),
            ),
            FunctionRow(
                "RQ-02",
                "Requirement hierarchy & AI decomposition",
                "Parent/child cascade with derived V-model level, plus next-level decomposition drafts and their accept step.",
                ("/api/v1/requirements/", "/api/v1/artifacts/",
                 "/api/v1/consistency-status/{task_id}/"),
                ("requirement", "ai_derivation"),
                ("/requirements",),
                ("backend/rest_api/tests/test_requirement_decompose_accept_1368.py",
                 "backend/rest_api/tests/test_requirement_level_readonly_1086.py",
                 "backend/application/tests/test_decompose_parent_coupling.py"),
            ),
            FunctionRow(
                "RQ-03",
                "Stakeholder needs & derivation",
                "Need CRUD and the derivation of system requirements from a need.",
                ("/api/v1/needs/", "/api/v1/workspaces/{workspace_pk}/needs/"),
                ("needs",),
                ("/needs",),
                ("backend/rest_api/tests/test_stakeholder_need_viewset_rest.py",
                 "backend/rest_api/tests/test_need_derive_requirements_accept_1095.py",
                 "backend/mcp_server/tests/test_needs_tool_group_dispatch.py"),
            ),
            FunctionRow(
                "RQ-04",
                "Requirement bundle export",
                "Export every requirement allocated to an architecture subtree, optionally LLM-compressed, with async polling.",
                ("/api/v1/attribute-schema/", "/api/v1/bundle-compression-status/{task_id}/"),
                ("requirement_bundle",),
                (),
                ("backend/rest_api/tests/test_requirement_bundle_export.py",
                 "backend/application/tests/test_requirement_bundle_service.py",
                 "backend/mcp_server/tests/test_requirement_bundle_tool_group.py"),
            ),
            FunctionRow(
                "RQ-05",
                "Requirement grouping & allocation",
                "Ordered visual groups and the flat requirement/allocation read used by the allocation views.",
                ("/api/v1/groups/", "/api/v1/allocations/"),
                ("group", "allocation"),
                ("/requirements",),
                ("backend/rest_api/tests/test_groups_api.py",
                 "backend/rest_api/tests/test_allocation_bulk.py",
                 "backend/mcp_server/tests/test_group_allocation_tools.py"),
            ),
        ),
    ),
    FunctionArea(
        "A2",
        "Architecture & MBSE",
        (
            FunctionRow(
                "AR-01",
                "Architecture element tree",
                "Single-root ordered element tree with re-parenting, release-impact preview and the ADR-028 release cascade.",
                ("/api/v1/architecture/", "/api/v1/architecture/{element_id}/release/",
                 "/api/v1/architecture/{element_id}/release-impact/",
                 "/api/v1/architecture/{element_id}/release-status/{task_id}/"),
                ("architecture",),
                ("/architecture",),
                ("backend/rest_api/tests/test_architecture_element_viewset_rest.py",
                 "backend/persistence/tests/test_architecture_element_hierarchy.py",
                 "backend/mcp_server/tests/test_architecture_tool_group_dispatch.py"),
            ),
            FunctionRow(
                "AR-02",
                "Architecture decomposition copilot",
                "Staged AI decomposition drafts (children + derived requirements) and the all-or-nothing commit.",
                ("/api/v1/workspaces/{workspace_id}/architecture/decompose/",
                 "/api/v1/workspaces/{workspace_id}/architecture/decompose/commit/"),
                ("architecture",),
                ("/architecture",),
                ("backend/rest_api/tests/test_architecture_decompose_caps.py",
                 "backend/application/tests/test_architecture_decompose.py",
                 "backend/mcp_server/tests/test_architecture_decompose_tool.py"),
            ),
            FunctionRow(
                "AR-03",
                "Interface control documents",
                "ICD contract revisions with direction, pre/postconditions, invariants and structured parameters.",
                ("/api/v1/icds/",),
                ("icd",),
                ("/icds",),
                ("backend/rest_api/tests/test_icd_views.py",
                 "backend/icd/tests/test_icd_parameter_service.py",
                 "backend/mcp_server/tests/test_icd_tools.py"),
            ),
            FunctionRow(
                "AR-04",
                "Diagrams",
                "Immutable diagram versions for block/flow/context/canvas/mermaid/node-graph payloads, incl. canvas strokes.",
                ("/api/v1/diagrams/", "/api/v1/diagrams/{pk}/canvas-strokes/",
                 "/api/v1/diagrams/{pk}/mermaid-source/", "/api/v1/diagrams/{pk}/mermaid-preview/"),
                ("diagram",),
                ("/diagrams",),
                ("backend/rest_api/tests/test_diagram_crud_views.py",
                 "backend/diagram/tests/test_node_graph_renderer.py",
                 "backend/mcp_server/tests/test_diagram_tool_group.py"),
            ),
        ),
    ),
    FunctionArea(
        "A3",
        "Traceability",
        (
            FunctionRow(
                "TR-01",
                "Trace links & link-type catalog",
                "Create/delete links over a 20-type built-in catalog with per-workspace overrides and allowed-pair validation.",
                ("/api/v1/trace-links/", "/api/v1/link-type-defaults/",
                 "/api/v1/workspaces/{workspace_id}/link-type-definitions/"),
                ("traceability", "link_type"),
                ("/traceability",),
                ("backend/rest_api/tests/test_tracelink_crud_rest.py",
                 "backend/link_types/tests/test_catalog.py",
                 "backend/mcp_server/tests/test_link_type_tool_group.py"),
            ),
            FunctionRow(
                "TR-02",
                "Traceability graph, coverage & VCRM",
                "Upstream/downstream traversal, requirement coverage, validation coverage and the VCRM export.",
                ("/api/v1/traceability/",),
                ("traceability", "context"),
                ("/traceability", "/connections", "/impact"),
                ("backend/traceability/tests/test_coverage_calculator.py",
                 "backend/traceability/tests/test_vcrm_report_generator.py",
                 "backend/mcp_server/tests/test_traceability_query_links_1098.py"),
            ),
            FunctionRow(
                "TR-03",
                "Ranked link suggestions",
                "Turn SE-Auditor missing-link findings into ranked, persisted suggestions a human accepts or rejects.",
                ("/api/v1/workspaces/{workspace_id}/traceability/suggest-links/",
                 "/api/v1/traceability/suggest-links-status/{task_id}/"),
                ("traceability", "suggestion"),
                (),
                ("backend/application/tests/test_traceability_suggest_service.py",
                 "backend/mcp_server/tests/test_suggest_links_async_1197.py"),
            ),
            FunctionRow(
                "TR-04",
                "Artifact tree, search & bulk write",
                "Generic artifact access: tree, comments anchor, server-side table query, filtered bulk edit and bulk transition.",
                ("/api/v1/artifacts/", "/api/v1/artifacts/bulk-update/",
                 "/api/v1/artifacts/bulk-transition/", "/api/v1/artifacts/table/",
                 "/api/v1/filters/dialects/", "/api/v1/filters/capabilities/",
                 "/api/v1/filters/validate/"),
                ("artifact",),
                (),
                ("backend/rest_api/tests/test_artifact_viewset_rest.py",
                 "backend/rest_api/tests/test_bulk_transition_view.py",
                 "backend/mcp_server/tests/test_artifact_lifecycle_tools.py"),
            ),
        ),
    ),
    FunctionArea(
        "A4",
        "Testing",
        (
            FunctionRow(
                "TE-01",
                "Test case management",
                "TestCase CRUD with Given/When/Then steps, scenario kind, AI-origin review flag and requirement linking.",
                ("/api/v1/test-cases/",),
                ("test",),
                ("/testcases",),
                ("backend/application/tests/test_test_service.py",
                 "backend/rest_api/tests/test_testcase_status_lowercase_453.py",
                 "backend/mcp_server/tests/test_test_case_tool_group_dispatch.py"),
            ),
            FunctionRow(
                "TE-02",
                "Test run execution",
                "Test runs with per-test-case result rows, upsert semantics and the derived aggregate status.",
                ("/api/v1/test-runs/",),
                ("test",),
                ("/test-runs",),
                ("backend/test_runs/tests/test_results_endpoint.py",
                 "backend/rest_api/tests/test_test_run_lifecycle_403.py",
                 "backend/application/tests/test_test_run_service.py"),
            ),
            FunctionRow(
                "TE-03",
                "Test plans",
                "Test-strategy artifact (ISTQB CTAL-TM) with its own workflow preset and REST/MCP surface.",
                ("/api/v1/test-plans/",),
                ("test_plan",),
                (),
                ("backend/rest_api/tests/test_test_plan_views.py",
                 "backend/application/tests/test_test_plan_service.py",
                 "backend/mcp_server/tests/test_test_plan_tool_group.py"),
            ),
        ),
    ),
    FunctionArea(
        "A5",
        "Baselines & change control",
        (
            FunctionRow(
                "BL-01",
                "Baselines, tags & diff",
                "Immutable snapshots in three scopes, structural comparison and additive rollback preview.",
                ("/api/v1/baselines/", "/api/v1/workspaces/{workspace_pk}/baselines/"),
                ("baseline",),
                ("/baselines",),
                ("backend/rest_api/tests/test_baseline_views.py",
                 "backend/baseline/tests/test_diff_value_based_398.py",
                 "backend/mcp_server/tests/test_baseline_tool_group.py"),
            ),
            FunctionRow(
                "BL-02",
                "Baseline gates & per-finding waivers",
                "Blocking SE-Auditor findings stop a baseline unless individually waived with a written reason.",
                ("/api/v1/baselines/", "/api/v1/audit/rules/"),
                ("baseline", "audit"),
                ("/baselines",),
                ("backend/application/tests/test_baseline_gate_waivers_821.py",
                 "backend/rest_api/tests/test_baseline_audit_gate_override_513.py"),
            ),
            FunctionRow(
                "CC-01",
                "Change requests & impact analysis",
                "CCB-style change control with a change set, graph-walk impact analysis and approver impact context.",
                ("/api/v1/change-requests/",),
                ("change_request",),
                ("/reviews",),
                ("backend/rest_api/tests/test_change_request_api.py",
                 "backend/application/tests/test_change_impact_service.py",
                 "backend/mcp_server/tests/test_change_request_analyze_impact_tool.py"),
            ),
            FunctionRow(
                "CC-02",
                "Review milestones",
                "Planned formal reviews (SRR/PDR/CDR/TRR/ORR) with an optional baseline binding and a frozen audit snapshot.",
                ("/api/v1/milestones/",),
                ("milestone",),
                (),
                ("backend/rest_api/tests/test_milestone_views_879.py",
                 "backend/mcp_server/tests/test_milestone_tool_group_879.py"),
            ),
        ),
    ),
    FunctionArea(
        "A6",
        "Governance & review",
        (
            FunctionRow(
                "GV-01",
                "Pending review queue",
                "Items one hop away from a human approval gate, plus the approve/reject/request-changes decisions.",
                ("/api/v1/reviews/", "/api/v1/reviews/pending/",
                 "/api/v1/workspaces/{workspace_id}/reviews/pending/"),
                ("review",),
                ("/reviews",),
                ("backend/rest_api/tests/test_review_pending_1089.py",
                 "backend/mcp_server/tests/test_review_tool_group.py"),
            ),
            FunctionRow(
                "GV-02",
                "Suggestion inbox",
                "Durable open proposals from capture or AI runs; a human accepts or rejects each one.",
                ("/api/v1/suggestions/", "/api/v1/suggestions/capture/",
                 "/api/v1/suggestions/{suggestion_id}/accept/",
                 "/api/v1/suggestions/{suggestion_id}/reject/"),
                ("suggestion",),
                (),
                ("backend/rest_api/tests/test_suggestion_views.py",
                 "backend/mcp_server/tests/test_suggestion_tool_group.py"),
            ),
            FunctionRow(
                "GV-03",
                "Advisory quality assessment",
                "LLM quality verdict for a Requirement/Adr/TestCase/Risk plus its assessment history.",
                ("/api/v1/workspaces/{workspace_id}/quality/assess/",
                 "/api/v1/workspaces/{workspace_id}/quality/{entity_type}/{entity_id}/"),
                ("quality",),
                (),
                ("backend/rest_api/tests/test_quality_views_378.py",
                 "backend/application/tests/test_quality_service_378.py",
                 "backend/mcp_server/tests/test_quality_tool_group_378.py"),
            ),
            FunctionRow(
                "GV-04",
                "SE-Auditor rules, run & waivers",
                "Rule catalogue, per-workspace audit run, automatic remediation, AI refactoring packages and waivers.",
                ("/api/v1/audit/rules/", "/api/v1/workspaces/{workspace_id}/audit/",
                 "/api/v1/workspaces/{workspace_id}/audit/remediate/",
                 "/api/v1/workspaces/{workspace_id}/audit/ai-review/",
                 "/api/v1/workspaces/{workspace_id}/audit/waivers/"),
                ("audit",),
                ("/audit",),
                ("backend/rest_api/tests/test_audit_rules_and_filters_1262.py",
                 "backend/rest_api/tests/test_audit_waivers_569_rest.py",
                 "backend/mcp_server/tests/test_audit_tool_group.py"),
            ),
            FunctionRow(
                "GV-05",
                "Audit log & event dead-letter queue",
                "Operation-level audit trail query and replay of failed domain events (MCP-only surface).",
                (),
                ("audit", "events"),
                (),
                ("backend/audit/tests/test_writer.py",
                 "backend/application/tests/test_audit_service.py",
                 "backend/mcp_server/tests/test_audit_tool_group.py"),
            ),
            FunctionRow(
                "GV-06",
                "RBAC, item permissions & enforcement",
                "Four workspace roles, item-level read/write/none rules, tenant-wide defaults and the mismatch log.",
                ("/api/v1/workspaces/{workspace_id}/permissions/",
                 "/api/v1/permission-defaults/", "/api/v1/permission-defaults/enforcement/",
                 "/api/v1/permission-defaults/enforcement/flip/",
                 "/api/v1/workspaces/{workspace_id}/permission-definition/",
                 "/api/v1/workspaces/{workspace_id}/permission-definition/reset/",
                 "/api/v1/permission-mismatches/"),
                ("permissions",),
                (),
                ("backend/auth_tenancy/tests/test_item_permission_rest.py",
                 "backend/rest_api/tests/test_rbac_role_auth_matrix.py",
                 "backend/mcp_server/tests/test_permissions_tool_group.py"),
            ),
        ),
    ),
    FunctionArea(
        "A7",
        "Workflow & configuration",
        (
            FunctionRow(
                "WF-01",
                "Workflow definitions & transitions",
                "Per-workspace state machines, allowed-transition listing, gated transitions and the outdate/reactivate escape hatch.",
                ("/api/v1/workflows/",),
                ("artifact",),
                ("/workflows",),
                ("backend/rest_api/tests/test_workflow_definition_views_rest.py",
                 "backend/workflow/tests/test_available_transitions.py",
                 "backend/workflow/tests/test_outdate_reactivate.py"),
            ),
            FunctionRow(
                "WF-02",
                "Global workflow defaults",
                "Tenant-wide default graphs (states, transitions, gates) that non-customized workspaces inherit.",
                ("/api/v1/workflow-defaults/",),
                ("workflow_default",),
                ("/workflows",),
                ("backend/rest_api/tests/test_global_default_smoke.py",
                 "backend/workflow/tests/test_global_definition_store_atomicity.py",
                 "backend/mcp_server/tests/test_workflow_default_tool_group.py"),
            ),
            FunctionRow(
                "WF-03",
                "Attribute definitions & catalog",
                "Per-type attribute schema (global defaults, workspace overrides), the reusable catalog and schema discovery.",
                ("/api/v1/attribute-catalog/", "/api/v1/attribute-defaults/",
                 "/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/",
                 "/api/v1/attribute-schema/"),
                ("attribute_catalog", "attribute_definition"),
                ("/attributes",),
                ("backend/rest_api/tests/test_attribute_catalog_views.py",
                 "backend/rest_api/tests/test_attribute_definition_views.py",
                 "backend/mcp_server/tests/test_attribute_definition_tools.py"),
            ),
            FunctionRow(
                "WF-04",
                "Attribute value migration (AWMS)",
                "Declarative migration plans: dry run, apply with before-images and a rollback to a previous run.",
                ("/api/v1/attribute-migration/plan/", "/api/v1/attribute-migration/apply/",
                 "/api/v1/attribute-migration/runs/",
                 "/api/v1/attribute-migration/runs/{run_id}/rollback/"),
                ("attribute_migration",),
                (),
                ("backend/rest_api/tests/test_attribute_migration_views.py",
                 "backend/attribute_definitions/tests/test_migration_plans.py",
                 "backend/mcp_server/tests/test_attribute_migration_tools.py"),
            ),
            FunctionRow(
                "WF-05",
                "Create-form & tree-display configuration",
                "Per-type dialog and navigation-tree field selection on three levels (user / workspace / global).",
                ("/api/v1/users/me/create-form-config/", "/api/v1/system/create-form-config/",
                 "/api/v1/workspaces/{workspace_id}/create-form-config/",
                 "/api/v1/users/me/tree-display-config/", "/api/v1/system/tree-display-config/",
                 "/api/v1/workspaces/{workspace_id}/tree-display-config/"),
                ("create_form_definition", "tree_display_config"),
                (),
                ("backend/rest_api/tests/test_create_form_config_views.py",
                 "backend/rest_api/tests/test_tree_display_config_views.py",
                 "backend/mcp_server/tests/test_create_form_config_tool_group.py"),
            ),
            FunctionRow(
                "WF-06",
                "Saved views & table state",
                "Named, re-runnable table views (private or workspace-shared) plus the caller's own per-table layout.",
                ("/api/v1/saved-views/", "/api/v1/saved-views/{pk}/",
                 "/api/v1/saved-views/{pk}/apply/", "/api/v1/users/me/table-view-state/",
                 "/api/v1/artifacts/table/"),
                ("saved_view",),
                (),
                ("backend/rest_api/tests/test_saved_view_views.py",
                 "backend/application/tests/test_table_query_service.py",
                 "backend/mcp_server/tests/test_saved_view_tools.py"),
            ),
            FunctionRow(
                "WF-07",
                "Preference values",
                "Registry of known preference keys with user < workspace < global resolution on three levels.",
                ("/api/v1/preference-values/registry/", "/api/v1/users/me/preference-values/",
                 "/api/v1/users/me/preference-values/effective/",
                 "/api/v1/workspaces/{workspace_id}/preference-values/",
                 "/api/v1/workspaces/{workspace_id}/preference-values/effective/",
                 "/api/v1/system/preference-values/", "/api/v1/users/me/preferences/"),
                ("preference",),
                ("/profile",),
                ("backend/rest_api/tests/test_preference_value_views.py",
                 "backend/mcp_server/tests/test_preference_tool_group.py"),
            ),
        ),
    ),
    FunctionArea(
        "A8",
        "AI, memory & prompts",
        (
            FunctionRow(
                "AI-01",
                "AI derivation",
                "LLM drafts for needs→requirements, requirement decomposition, architecture suggestions, risks, ADRs and glossary terms.",
                (),
                ("ai_derivation",),
                (),
                ("backend/rest_api/tests/test_ai_derivation_rest_parity_1358.py",
                 "backend/application/tests/test_ai_derivation_service.py",
                 "backend/mcp_server/tests/test_ai_derivation_tool_group.py"),
            ),
            FunctionRow(
                "AI-02",
                "AI summaries",
                "On-demand artifact summary, per-type workspace rosters, manual refresh and degradation reporting.",
                ("/api/v1/artifacts/{artifact_id}/summary/",
                 "/api/v1/workspaces/{workspace_id}/summaries/",
                 "/api/v1/workspaces/{workspace_id}/summaries/{artifact_type}/",
                 "/api/v1/workspaces/{workspace_id}/summaries/{artifact_type}/refresh/"),
                ("summary",),
                (),
                ("backend/rest_api/tests/test_artifact_summary_1792.py",
                 "backend/application/tests/test_artifact_summary_service.py",
                 "backend/mcp_server/tests/test_summary_tools.py"),
            ),
            FunctionRow(
                "AI-03",
                "Long-term memory",
                "Workspace/user/artifact memory tiers on pgvector, semantic query, digest, ask and GDPR export/delete.",
                ("/api/v1/memory/me/", "/api/v1/workspaces/{workspace_id}/memory/entries/",
                 "/api/v1/workspaces/{workspace_id}/memory/search/",
                 "/api/v1/workspaces/{workspace_id}/memory/digest/",
                 "/api/v1/workspaces/{workspace_id}/memory/ask/",
                 "/api/v1/artifacts/{artifact_id}/memory/", "/api/v1/system/memory/entries/",
                 "/api/v1/system/memory/projection/",
                 "/api/v1/system/memory/workspaces/"),
                ("memory",),
                ("/memory",),
                ("backend/memory/tests/test_memory_rest.py",
                 "backend/application/tests/test_memory_settings_service.py",
                 "backend/mcp_server/tests/test_memory_tool_group.py"),
            ),
            FunctionRow(
                "AI-04",
                "Prompt templates & variables",
                "Versioned prompt slots with workspace overrides, a variable catalog and the three offline validation stages.",
                ("/api/v1/prompt-templates/", "/api/v1/prompt-templates/slots/",
                 "/api/v1/prompt-templates/slots/{name}/validate/",
                 "/api/v1/prompt-templates/slots/{name}/render-preview/",
                 "/api/v1/prompt-templates/slots/{name}/review/",
                 "/api/v1/prompt-variables/", "/api/v1/prompt-variables/{name}/"),
                ("prompt_template", "prompt_variable"),
                ("/settings",),
                ("backend/rest_api/tests/test_prompt_template_slots.py",
                 "backend/rest_api/tests/test_prompt_validation_2264.py",
                 "backend/mcp_server/tests/test_prompt_template_tool_group.py"),
            ),
            FunctionRow(
                "AI-05",
                "LLM, review-policy & context-graph settings",
                "Tenant LLM settings, per-workspace AI review policy, the derived Context Graph and admin embedding maintenance.",
                ("/api/v1/llm-settings/", "/api/v1/workspaces/{workspace_id}/review-policy/",
                 "/api/v1/workspaces/{workspace_id}/context-graph-settings/",
                 "/api/v1/workspaces/{workspace_id}/context-graph-settings/rebuild/",
                 "/api/v1/system/artifact-vector-settings/"),
                (),
                ("/settings",),
                ("backend/rest_api/tests/test_review_policy_views.py",
                 "backend/rest_api/tests/test_context_graph_settings_views.py",
                 "backend/llm_adapter/tests/test_provider_contracts.py"),
            ),
        ),
    ),
    FunctionArea(
        "A9",
        "Documents & collaboration",
        (
            FunctionRow(
                "DC-01",
                "Documents & reading view",
                "Markdown document artifact with numbered chapters, per-field edit locks and a freeze on release.",
                ("/api/v1/documents/",),
                ("document",),
                ("/documents",),
                ("backend/rest_api/tests/test_document_views.py",
                 "backend/application/tests/test_document_service.py",
                 "backend/mcp_server/tests/test_document_tool_group.py"),
            ),
            FunctionRow(
                "DC-02",
                "Work items",
                "Progress-bearing nodes inside a document, with resume hints, blocked reason and a tier-driven workflow.",
                ("/api/v1/work-items/",),
                ("work_item",),
                (),
                ("backend/rest_api/tests/test_work_item_views.py",
                 "backend/application/tests/test_work_item_service.py",
                 "backend/mcp_server/tests/test_work_item_tool_group.py"),
            ),
            FunctionRow(
                "DC-03",
                "Comments & notifications",
                "Artifact comment threads plus the caller's own notification feed and delivery preferences.",
                ("/api/v1/comments/", "/api/v1/artifacts/{artifact_id}/comments/",
                 "/api/v1/notifications/", "/api/v1/users/me/notification-preferences/"),
                ("comment",),
                (),
                ("backend/rest_api/tests/test_comment_endpoints.py",
                 "backend/rest_api/tests/test_notification_endpoints.py",
                 "backend/mcp_server/tests/test_comment_tool_group.py"),
            ),
        ),
    ),
    FunctionArea(
        "A10",
        "Search & discovery",
        (
            FunctionRow(
                "SR-01",
                "Hybrid artifact search",
                "Lexical, full-text and embedding search across artifact types, RRF-fused, with an absolute relevance score.",
                ("/api/v1/search/",),
                ("artifact",),
                (),
                ("backend/rest_api/tests/test_search_views.py",
                 "backend/application/tests/test_search_service.py",
                 "backend/application/tests/test_search_semantic_fusion.py"),
            ),
        ),
    ),
    FunctionArea(
        "A11",
        "Glossary & terminology",
        (
            FunctionRow(
                "GL-01",
                "Glossary terms & references",
                "Term catalog with version-pinned reference tokens, resolve / insert / upgrade-to-head.",
                ("/api/v1/glossary/",),
                ("glossary",),
                ("/glossary",),
                ("backend/rest_api/tests/test_glossary_references_1266.py",
                 "backend/application/tests/test_glossary_service.py",
                 "backend/mcp_server/tests/test_glossary_reference_tools.py"),
            ),
        ),
    ),
    FunctionArea(
        "A12",
        "Goals & strategy",
        (
            FunctionRow(
                "GO-01",
                "Goals & MainGoal",
                "Lineage-versioned goals and the approved-goal aggregate (MainGoal) that summarizes a workspace.",
                ("/api/v1/goals/", "/api/v1/main-goals/"),
                ("goal", "main_goal"),
                ("/goals",),
                ("backend/rest_api/tests/test_goal_views_rest.py",
                 "backend/rest_api/tests/test_main_goal_views.py",
                 "backend/mcp_server/tests/test_goal_tools.py"),
            ),
        ),
    ),
    FunctionArea(
        "A13",
        "Decision & issue records",
        (
            FunctionRow(
                "RC-01",
                "ADRs",
                "Architecture decision records with supersede link, derive-from-decision and workflow states.",
                ("/api/v1/adrs/",),
                ("adr",),
                ("/adrs",),
                ("backend/rest_api/tests/test_adr_viewset_rest.py",
                 "backend/application/tests/test_adr_service.py",
                 "backend/mcp_server/tests/test_entity_surface_parity.py"),
            ),
            FunctionRow(
                "RC-02",
                "Risks",
                "Risk register with probability/impact, mitigation strategy and trace links to what it threatens.",
                ("/api/v1/risks/",),
                ("risk",),
                ("/risks",),
                ("backend/rest_api/tests/test_risk_issue_change_request_views_rest.py",
                 "backend/application/tests/test_risk_service.py",
                 "backend/mcp_server/tests/test_entity_surface_parity.py"),
            ),
            FunctionRow(
                "RC-03",
                "Issues",
                "Tracked defects/improvements with severity, tags, assignees and a lowercase workflow vocabulary.",
                ("/api/v1/issues/",),
                ("issue",),
                ("/issues",),
                ("backend/rest_api/tests/test_issue_tags.py",
                 "backend/application/tests/test_issue_service.py",
                 "backend/mcp_server/tests/test_entity_surface_parity.py"),
            ),
        ),
    ),
    FunctionArea(
        "A14",
        "Interview-driven elicitation",
        (
            FunctionRow(
                "IV-01",
                "Interviews",
                "Guided elicitation sessions (single- or multi-artifact) that formalize their answers into real artifacts.",
                ("/api/v1/interviews/",),
                ("interview",),
                ("/interviews",),
                ("backend/rest_api/tests/test_interview_views.py",
                 "backend/application/tests/test_interview_service.py",
                 "backend/mcp_server/tests/test_interview_tool_group.py"),
            ),
        ),
    ),
    FunctionArea(
        "A15",
        "Import & export",
        (
            FunctionRow(
                "IX-01",
                "CSV bulk import & export",
                "Workspace-scoped CSV import/export for the transferable artifact types, with strict value semantics.",
                ("/api/v1/workspaces/{pk}/import/csv/", "/api/v1/workspaces/{pk}/export/csv/"),
                (),
                ("/import",),
                ("backend/rest_api/tests/test_csv_import.py",
                 "backend/rest_api/tests/test_csv_export.py",
                 "backend/application/tests/test_import_service.py"),
            ),
            FunctionRow(
                "IX-02",
                "ReqIF 1.2 import & export",
                "Requirements-interchange round trip including requirements, test cases and ICDs.",
                ("/api/v1/workspaces/{pk}/export/reqif/",
                 "/api/v1/workspaces/{pk}/import/reqif/"),
                (),
                ("/data-transfer",),
                ("backend/rest_api/tests/test_reqif_import.py",
                 "backend/rest_api/tests/test_reqif_export.py",
                 "backend/application/tests/test_reqif_export_service.py"),
            ),
            FunctionRow(
                "IX-03",
                "Snapshots & generic export",
                "Full workspace snapshot export/import, on-demand ZIP export with polling, and per-entity export.",
                ("/api/v1/workspaces/{pk}/export/snapshot/",
                 "/api/v1/workspaces/{pk}/import/snapshot/",
                 "/api/v1/workspaces/{pk}/export/entity/",
                 "/api/v1/workspaces/{pk}/export/snapshot/zip/",
                 "/api/v1/workspaces/{pk}/export/snapshot/zip/{export_id}/status/",
                 "/api/v1/workspaces/{pk}/export/snapshot/zip/{export_id}/download/"),
                (),
                ("/data-transfer",),
                ("backend/rest_api/tests/test_snapshot_endpoints.py",
                 "backend/rest_api/tests/test_generic_export.py",
                 "backend/application/tests/test_workspace_snapshot_service.py"),
            ),
        ),
    ),
    FunctionArea(
        "A16",
        "Administration & operations",
        (
            FunctionRow(
                "OP-01",
                "Backups & restore",
                "Admin-only artifact-level backup/restore with a captcha confirmation and an audit record.",
                ("/api/v1/admin/backups/", "/api/v1/admin/restore/"),
                ("admin",),
                ("/system-settings",),
                ("backend/admin_ops/tests/test_rest.py",
                 "backend/admin_ops/tests/test_checked_restore_p7.py",
                 "backend/mcp_server/tests/test_admin_tool_group.py"),
            ),
            FunctionRow(
                "OP-02",
                "System health, banners, themes & rate limits",
                "Infra snapshot, global/workspace banners, theme palettes and runtime-configurable throttles.",
                ("/api/v1/admin/health/", "/api/v1/admin/rate-limits/",
                 "/api/v1/admin/rate-limits/global/", "/api/v1/admin/banners/global/",
                 "/api/v1/workspaces/{workspace_id}/banner/", "/api/v1/admin/theme-palettes/",
                 "/api/v1/users/me/theme-preference/", "/api/v1/system/theme-default/"),
                (),
                ("/system-settings",),
                ("backend/admin_ops/tests/test_health_rest.py",
                 "backend/admin_ops/tests/test_banner_rest.py",
                 "backend/admin_ops/tests/test_theme_palette_rest.py"),
            ),
            FunctionRow(
                "OP-03",
                "Users, workspaces & members",
                "Tenant user lifecycle, tenant-admin grants, workspace lifecycle and member role suspend/reactivate.",
                ("/api/v1/users/", "/api/v1/users/{pk}/activate/", "/api/v1/users/{pk}/deactivate/",
                 "/api/v1/users/{pk}/tenant-admin/", "/api/v1/workspaces/",
                 "/api/v1/workspaces/{workspace_id}/members/",
                 "/api/v1/workspaces/{workspace_id}/members/{user_id}/suspend/",
                 "/api/v1/workspaces/{workspace_id}/members/{user_id}/reactivate/"),
                ("user", "workspace"),
                ("/user-management",),
                ("backend/rest_api/tests/test_user_management_views.py",
                 "backend/auth_tenancy/tests/test_workspace_members_mutations.py",
                 "backend/mcp_server/tests/test_users_tool_group.py"),
            ),
            FunctionRow(
                "OP-04",
                "SE metrics",
                "Registered metric catalog and the cached per-workspace computation with a volatility timeframe.",
                ("/api/v1/metrics/",),
                ("metrics",),
                ("/metrics",),
                ("backend/rest_api/tests/test_metrics_views.py",
                 "backend/se_metrics/tests/test_registry_1265.py",
                 "backend/mcp_server/tests/test_metrics_tool_group.py"),
            ),
        ),
    ),
    FunctionArea(
        "A17",
        "Authentication & tenancy",
        (
            FunctionRow(
                "AU-01",
                "Login, MFA & session",
                "Cookie JWT login (two-step with TOTP), silent refresh, logout, password change and MFA enrolment.",
                ("/api/v1/auth/login/", "/api/v1/auth/login/mfa/", "/api/v1/auth/logout/",
                 "/api/v1/auth/refresh/", "/api/v1/auth/me/",
                 "/api/v1/auth/password/change/", "/api/v1/auth/mfa/status/",
                 "/api/v1/auth/mfa/totp/enroll/", "/api/v1/auth/mfa/totp/confirm/",
                 "/api/v1/auth/mfa/disable/",
                 "/api/v1/auth/mfa/recovery-codes/regenerate/"),
                (),
                ("/profile",),
                ("backend/rest_api/tests/test_auth_login.py",
                 "backend/rest_api/tests/test_mfa_views_1308.py",
                 "backend/rest_api/tests/test_auth_refresh.py"),
            ),
            FunctionRow(
                "AU-02",
                "API keys",
                "Per-agent API keys with workspace fence, granular scopes and tool-group curation.",
                ("/api/v1/api-keys/",),
                (),
                ("/user-management",),
                ("backend/auth_tenancy/tests/test_api_key_rest.py",
                 "backend/rest_api/tests/test_api_key_tool_groups_rest.py",
                 "backend/auth_tenancy/tests/test_api_key_granular_scopes_865.py"),
            ),
            FunctionRow(
                "AU-03",
                "Tenancy & row-level security",
                "Thread-local tenant context with RLS on every tenant-scoped table and the accessible-workspace resolution.",
                ("/api/v1/workspaces/",),
                (),
                (),
                ("backend/persistence/tests/test_rls_coverage.py",
                 "backend/auth_tenancy/tests/test_tenant_context.py",
                 "backend/persistence/tests/test_tenant_isolation.py"),
            ),
        ),
    ),
    FunctionArea(
        "A18",
        "Clients & integrations",
        (
            FunctionRow(
                "CI-01",
                "MCP transports & tool catalogue",
                "Streamable HTTP and SSE transports, stdio bridge, protocol negotiation and the tool-group catalogue.",
                (),
                ("tool",),
                (),
                ("backend/mcp_server/tests/test_mcp_canonical_route_1292.py",
                 "backend/mcp_server/tests/test_streamable_http_session.py",
                 "backend/mcp_server/tests/test_introspection_tool_group.py"),
            ),
            FunctionRow(
                "CI-02",
                "Client installers",
                "One page per supported MCP client, rendered from one registry so the config artefacts cannot drift.",
                (),
                (),
                (),
                ("clients/registry.yaml",
                 "scripts/clients/render.py",
                 "scripts/tests/test_client_plugin_parity.py"),
            ),
            FunctionRow(
                "CL-01",
                "Android client",
                "Native Kotlin/Jetpack Compose second client on the same `/api/v1/` surface: quick capture into the suggestion inbox, multi-kind interviews with an offline turn queue, search, and an Android Automotive surface.",
                (),
                (),
                (),
                ("android/README.md",
                 ".github/workflows/android.yml",
                 "android/settings.gradle.kts"),
            ),
        ),
    ),
)


# ---------------------------------------------------------------------------
# Derived model
# ---------------------------------------------------------------------------
@dataclass
class Catalog:
    """Everything the page renders, plus the sources it was derived from."""

    workflow_presets: tuple[tuple[str, str], ...]
    tier_driven: tuple[str, ...]
    artifact_backed: dict[str, tuple[str, str]]
    rest_entries: tuple[RestEntry, ...]
    service_endpoints: tuple[tuple[str, str], ...]
    frontend_routes: tuple[str, ...]
    mcp_groups: dict[str, list[str]]
    entities: tuple[EntityRow, ...] = ENTITY_ROWS
    areas: tuple[FunctionArea, ...] = FUNCTION_AREAS
    problems: list[str] = field(default_factory=list)

    # -- lookups ----------------------------------------------------------
    @property
    def rest_keys(self) -> frozenset[str]:
        """Every declared route, converter-collapsed, for reference matching."""
        return frozenset(route_key(entry.path) for entry in self.rest_entries)

    @property
    def router_collections(self) -> tuple[str, ...]:
        return tuple(
            entry.path for entry in self.rest_entries if entry.kind in {"router", "alias"}
        )

    @property
    def canonical_collections(self) -> tuple[str, ...]:
        return tuple(
            entry.path for entry in self.rest_entries if entry.kind == "router"
        )

    @property
    def tool_count(self) -> int:
        return sum(len(names) for names in self.mcp_groups.values())


def build_catalog() -> Catalog:
    """Read every source and return the derived catalog (with problems)."""
    workflow_presets = parse_workflow_item_types(_read(ITEM_TYPES_REL))
    tier_driven = parse_tier_driven_item_types(_read(ITEM_TYPES_REL))
    artifact_backed = parse_artifact_backed_types(_read(ARTIFACT_BACKING_REL))
    rest_entries = parse_rest_entries(_read(REST_URLS_REL))
    service_endpoints = parse_service_endpoints(_read(SERVICE_URLS_REL))
    frontend_routes = parse_frontend_routes(_read(FRONTEND_ROUTES_REL))
    mcp_groups = group_tools(load_manifest())

    catalog = Catalog(
        workflow_presets=workflow_presets,
        tier_driven=tier_driven,
        artifact_backed=artifact_backed,
        rest_entries=rest_entries,
        service_endpoints=service_endpoints,
        frontend_routes=frontend_routes,
        mcp_groups=mcp_groups,
    )
    catalog.problems = validate(catalog)
    return catalog


def validate(catalog: Catalog) -> list[str]:
    """Return every unresolved reference and every coverage gap."""
    problems: list[str] = []
    rest_keys = catalog.rest_keys
    collections = set(catalog.canonical_collections)
    groups = set(catalog.mcp_groups)
    ui_routes = set(catalog.frontend_routes)

    # -- entity table -----------------------------------------------------
    for row in catalog.entities:
        if route_key(row.rest) not in rest_keys:
            problems.append(
                f"entity {row.entity}: REST path {row.rest} is not declared in "
                f"{REST_URLS_REL.as_posix()}"
            )
        if row.mcp_prefix and row.mcp_prefix not in groups:
            problems.append(
                f"entity {row.entity}: MCP group {row.mcp_prefix!r} is not in the manifest"
            )

    # -- function areas ---------------------------------------------------
    for area in catalog.areas:
        for row in area.rows:
            for rest in row.rest:
                if route_key(rest) not in rest_keys:
                    problems.append(
                        f"{row.fid} {row.name}: REST path {rest} is not declared in "
                        f"{REST_URLS_REL.as_posix()}"
                    )
            for prefix in row.mcp:
                if prefix not in groups:
                    problems.append(
                        f"{row.fid} {row.name}: MCP group {prefix!r} is not in the manifest"
                    )
            for route in row.ui:
                if route not in ui_routes:
                    problems.append(
                        f"{row.fid} {row.name}: UI route {route} is not in the shell's "
                        f"route table ({FRONTEND_ROUTES_REL.as_posix()})"
                    )
            for check in row.checks:
                if not (REPO_ROOT / check).exists():
                    problems.append(
                        f"{row.fid} {row.name}: verification pointer {check} does not exist"
                    )

    # -- completeness: nothing may exist undocumented ----------------------
    referenced_collections = {route_key(row.rest) for row in catalog.entities}
    for area in catalog.areas:
        for row in area.rows:
            referenced_collections.update(route_key(rest) for rest in row.rest)
    undocumented = sorted(
        path for path in collections if route_key(path) not in referenced_collections
    )
    if undocumented:
        problems.append(
            "router collection(s) documented nowhere in the catalog: "
            f"{undocumented}"
        )

    declared_aliases = {
        API_PREFIX + "/" + name + "/" for name in REST_ALIASES
    }
    actual_aliases = {
        entry.path for entry in catalog.rest_entries if entry.kind == "alias"
    }
    if declared_aliases != actual_aliases:
        problems.append(
            "REST_ALIASES out of sync with the URLconf: declared "
            f"{sorted(declared_aliases)}, URLconf has {sorted(actual_aliases)}"
        )
    for alias, canonical in REST_ALIASES.items():
        if API_PREFIX + "/" + canonical + "/" not in collections:
            problems.append(
                f"alias {alias!r} points at {canonical!r}, which is not a router collection"
            )

    referenced_groups: set[str] = {row.mcp_prefix for row in catalog.entities if row.mcp_prefix}
    for area in catalog.areas:
        for row in area.rows:
            referenced_groups.update(row.mcp)
    missing_groups = sorted(groups - referenced_groups)
    if missing_groups:
        problems.append(f"MCP tool group(s) documented nowhere in the catalog: {missing_groups}")

    # -- the registries must agree with each other -------------------------
    preset_types = {item for item, _preset in catalog.workflow_presets}
    unknown_backed = sorted(set(catalog.artifact_backed) - preset_types - set(catalog.tier_driven))
    if unknown_backed:
        problems.append(
            "artifact-backed type(s) with no workflow preset and no tier entry: "
            f"{unknown_backed}"
        )

    return problems


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
def _cell(values: Iterable[str]) -> str:
    rendered = ", ".join(values)
    return rendered if rendered else "—"


def _preset_cell(catalog: Catalog, entity: str) -> str:
    if entity in catalog.tier_driven:
        if entity == "WorkItem":
            return "`work_item_<tier>` (tier-driven)"
        return "`minimal` / `standard` / `extended` (tier-driven)"
    for item, preset in catalog.workflow_presets:
        if item == entity:
            return "`" + preset + "`"
    return "—"


def _group_cell(catalog: Catalog, prefix: str) -> str:
    if not prefix:
        return "—"
    return "`" + prefix + "` (" + str(len(catalog.mcp_groups[prefix])) + ")"


def render(catalog: Catalog) -> str:
    """Render the complete catalog page. Deterministic; no timestamps."""
    out: list[str] = []
    add = out.append

    add("# Feature Catalog — verifiable function & artifact inventory")
    add("")
    add("> **Generated file — do not edit.** `docs/FEATURE_CATALOG.md` is rendered by")
    add("> `scripts/generate_feature_catalog.py` from the repository's own registries;")
    add("> `scripts/tests/test_feature_catalog_drift.py` fails CI when the page and")
    add("> those registries disagree. Regenerate with")
    add("> `python3 scripts/generate_feature_catalog.py --write`.")
    add(">")
    add("> Purpose: let a human or an agent confirm, for **any** function, artifact type,")
    add("> endpoint or tool of this system, that it exists and where it is verified —")
    add("> without trusting prose. Nothing here is estimated.")
    add("")

    # -- §1 how to verify -------------------------------------------------
    add("## 1. How to verify a row")
    add("")
    add("Every claim in this file is checkable with one lookup. Pick a row, then walk")
    add("the column that corresponds to what you doubt:")
    add("")
    add("| Doubt about | Check it against |")
    add("|-------------|------------------|")
    add("| An entity or preset (§3) | `backend/workflow/item_types.py` (preset key), "
        "`backend/persistence/artifact_backing.py` (backing), "
        "`backend/rest_api/urls.py` (collection) |")
    add("| A REST path (§3, §4, §5) | §5 lists every route declared in "
        "`backend/rest_api/urls.py`; a route not in §5 is not declared there |")
    add("| An MCP tool (§3, §6) | §6 lists every tool in "
        "`docs/agent-templates/tool-manifest.json`; confirm a single tool with "
        "`grep '\"name\": \"<prefix>.<tool>\"' docs/agent-templates/tool-manifest.json` |")
    add("| A UI route (§3) | `frontend/src/components/NavigationShell/NavigationShell.tsx` "
        "(the `<Route path=...>` table lists exactly the routes in §3) |")
    add("| That a function works | run the test file(s) in the \"Verified by\" column: "
        "`python3 -m pytest <path> -q` |")
    add("")
    add("Checklist for a new function or artifact type:")
    add("")
    add("1. Locate it in §3 (entity) or §4 (function). **A missing row is a bug in this")
    add("   page, not proof the feature does not exist** — regenerate and see §8.")
    add("2. Confirm its REST path appears verbatim in §5.")
    add("3. Confirm its MCP tools appear in §6 (or that the row says `—`, meaning it is")
    add("   intentionally REST/UI-only).")
    add("4. Run the referenced test file. A green run plus steps 2–3 is the evidence.")
    add("5. If the page *should* have changed and did not, the registries and this file")
    add("   have drifted: run `python3 scripts/generate_feature_catalog.py --check`.")
    add("")

    # -- §2 totals --------------------------------------------------------
    add("## 2. Inventory totals")
    add("")
    add("| Fact | Value | Derived from |")
    add("|------|------:|--------------|")
    add("| Workflow item types with a dedicated preset | "
        + str(len(catalog.workflow_presets)) + " | `WORKFLOW_ITEM_TYPES` |")
    add("| Tier-driven workflow item types | " + str(len(catalog.tier_driven))
        + " | `TIER_DRIVEN_ITEM_TYPES` |")
    add("| Artifact-backed entity types | " + str(len(catalog.artifact_backed))
        + " | `ARTIFACT_TYPE_MODELS` |")
    add("| REST router collections (canonical) | "
        + str(len(catalog.canonical_collections)) + " | `rest_api/urls.py` |")
    add("| REST router registrations (incl. legacy aliases) | "
        + str(len(catalog.router_collections)) + " | `rest_api/urls.py` |")
    add("| REST URLconf entries rendered in §5 (router + explicit) | "
        + str(len(catalog.rest_entries)) + " | `rest_api/urls.py` |")
    add("| MCP tool groups (prefixes) | " + str(len(catalog.mcp_groups))
        + " | `tool-manifest.json` |")
    add("| MCP tools | " + str(catalog.tool_count) + " | `tool-manifest.json` |")
    add("| UI routes in the authenticated shell | "
        + str(len(catalog.frontend_routes)) + " | `NavigationShell.tsx` |")
    add("")
    add("ViewSet-level `@action` routes are **not** counted here; see §8.")
    add("")

    # -- §3 artifact/entity table -----------------------------------------
    add("## 3. Artifact & entity types")
    add("")
    add("One row per entity the system stores and exposes. `Soft-delete` is derived:")
    add("a type can be outdated only if it owns a backing `Artifact` row, because the")
    add("outdate escape hatch sets a flag on that row (`workflow.services.outdate`).")
    add("")
    add("| Entity | Workflow preset | Artifact-backed | Soft-delete | REST collection | MCP group | Note |")
    add("|--------|-----------------|:---------------:|:-----------:|-----------------|-----------|------|")
    for row in catalog.entities:
        backed = row.entity in catalog.artifact_backed
        add(
            "| **" + row.entity + "** | "
            + _preset_cell(catalog, row.entity) + " | "
            + ("yes" if backed else "no") + " | "
            + ("yes" if backed else "n/a") + " | "
            + "`" + row.rest + "` | "
            + _group_cell(catalog, row.mcp_prefix) + " | "
            + (row.note or "—") + " |"
        )
    add("")

    # -- §4 function areas ------------------------------------------------
    add("## 4. Function areas")
    add("")
    add("Grouped by domain. `REST` lists only routes this module can verify in §5; a")
    add("blank cell means the function has no REST surface (MCP-only, UI-only or")
    add("service-internal). `Verified by` names the test files that exercise the row.")
    add("")
    for area in catalog.areas:
        add("### " + area.key + " · " + area.title)
        add("")
        add("| ID | Function | What it does | REST | MCP group | UI route | Verified by |")
        add("|----|----------|--------------|------|-----------|----------|-------------|")
        for row in area.rows:
            add(
                "| `" + row.fid + "` | **" + row.name + "** | " + row.does + " | "
                + _cell("`" + path + "`" for path in row.rest) + " | "
                + _cell(_group_cell(catalog, prefix) for prefix in row.mcp) + " | "
                + _cell("`" + route + "`" for route in row.ui) + " | "
                + _cell("`" + check + "`" for check in row.checks) + " |"
            )
        add("")

    # -- §5 REST route inventory ------------------------------------------
    add("## 5. Complete REST route inventory")
    add("")
    add("Every route declared in `backend/rest_api/urls.py`, mounted under `/api/v1/`.")
    add("This is the full declared URLconf — if a path is not listed here it is not")
    add("declared as a route (a ViewSet `@action` excepted, see §8).")
    add("")
    add("### 5.1 Router collections")
    add("")
    add("| Collection | ViewSet | Kind |")
    add("|------------|---------|------|")
    router_rows = [
        entry for entry in catalog.rest_entries if entry.kind in {"router", "alias"}
    ]
    for entry in sorted(router_rows, key=lambda item: (item.kind != "router", item.path)):
        add(
            "| `" + entry.display + "` | `" + entry.view + "` | "
            + ("collection" if entry.kind == "router" else "legacy alias")
            + " |"
        )
    add("")
    add("### 5.2 Explicitly declared routes")
    add("")
    add("| Route | Handler |")
    add("|-------|---------|")
    path_rows = [entry for entry in catalog.rest_entries if entry.kind == "path"]
    for entry in sorted(path_rows, key=lambda item: item.path):
        add("| `" + entry.display + "` | `" + entry.view + "` |")
    add("")

    # -- §6 MCP inventory --------------------------------------------------
    add("## 6. Complete MCP tool inventory")
    add("")
    add("Every tool in `docs/agent-templates/tool-manifest.json`, grouped by the prefix")
    add("before the first dot. Tools are called as `<prefix>.<tool>`.")
    add("")
    add("| Group | Tools | Names |")
    add("|-------|------:|-------|")
    for prefix in sorted(catalog.mcp_groups):
        names = catalog.mcp_groups[prefix]
        add(
            "| `" + prefix + "` | " + str(len(names)) + " | "
            + ", ".join("`" + name + "`" for name in names) + " |"
        )
    add("")

    # -- §7 service endpoints ---------------------------------------------
    add("## 7. Service & transport endpoints")
    add("")
    add("Top-level URLconf (`backend/reqogniloom/urls.py`) — everything that is not")
    add("part of the `/api/v1/` REST surface.")
    add("")
    add("| Endpoint | Handler |")
    add("|----------|---------|")
    for path, view in sorted(catalog.service_endpoints):
        add("| `" + path + "` | `" + view + "` |")
    add("")

    # -- §8 known gaps ----------------------------------------------------
    add("## 8. Known gaps")
    add("")
    add("Stated so that a missing row is never mistaken for a missing feature.")
    add("")
    add("1. **ViewSet `@action` routes are not enumerated.** Routes such as")
    add("   `GET /requirements/{id}/diff/` are declared on the view class, not in the")
    add("   URLconf, so §5 cannot list them. The authoritative runtime list is the")
    add("   generated OpenAPI document: `GET /api/v1/schema/` (or `/openapi.json`),")
    add("   also available offline via `manage.py spectacular`.")
    add("2. **The `test` group covers two entities.** `TestCase` tools are named")
    add("   `test.*`; `TestRun` tools use a `run_` infix (`test.run_create`,")
    add("   `test.run_report_results`, ...). Both rows point at the same prefix.")
    add("3. **Search lives in the `artifact` group.** There is no `search.*` prefix;")
    add("   the tool is `artifact.search`.")
    add("4. **REST-only surfaces.** Import/export, authentication, notifications and")
    add("   most admin operations have no MCP counterpart by design; their rows show")
    add("   `—` in the MCP column rather than a guess.")
    add("5. **`/api/v1/mcp/` is a deprecated alias.** The canonical MCP path is `/mcp/`;")
    add("   the alias answers with `Deprecation`/`Sunset` headers.")
    add("6. **The UI table is the authenticated shell only.** `/login` and the")
    add("   unauthenticated handlers live above the route table in `AuthGate`.")
    add("7. **A test pointer is not a test result.** §4 names the file that covers a")
    add("   row; it does not claim the suite is green right now.")
    add("")

    # Trailing blank separator lines are dropped and exactly one final newline is
    # emitted: a file ending in "\n\n" trips `git diff --check` ("new blank line
    # at EOF"), which this repository runs before review.
    return "\n".join(out).rstrip("\n") + "\n"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv: Sequence[str] | None = None) -> int:
    """``--write`` regenerates the page; the default (and ``--check``) verifies."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--write",
        action="store_true",
        help=f"rewrite {CATALOG_REL.as_posix()} from the registries",
    )
    mode.add_argument(
        "--check",
        action="store_true",
        help="verify the page and write nothing (the default)",
    )
    args = parser.parse_args(argv)

    try:
        catalog = build_catalog()
    except CatalogError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if catalog.problems:
        for problem in catalog.problems:
            print(problem, file=sys.stderr)
        print(
            f"\n{len(catalog.problems)} unresolved reference(s) or coverage gap(s).",
            file=sys.stderr,
        )
        return 1

    rendered = render(catalog)
    target = REPO_ROOT / CATALOG_REL
    current = target.read_text(encoding="utf-8") if target.exists() else None

    if not args.write:
        if current is None:
            print(f"{CATALOG_REL.as_posix()} does not exist.", file=sys.stderr)
            return 1
        if current != rendered:
            print(
                f"{CATALOG_REL.as_posix()} is stale. Regenerate with:\n"
                "  python3 scripts/generate_feature_catalog.py --write",
                file=sys.stderr,
            )
            return 1
        print(f"{CATALOG_REL.as_posix()} matches the registries.")
        return 0

    if current == rendered:
        print(f"{CATALOG_REL.as_posix()} is already current.")
        return 0
    target.write_text(rendered, encoding="utf-8")
    print(f"Rewrote {CATALOG_REL.as_posix()} from the registries.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
