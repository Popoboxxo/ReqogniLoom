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

ViewSet ``@action`` routes
--------------------------
``@action(detail=...)`` routes are declared on the view class, not in the
URLconf, so a URLconf-only parse would leave them invisible. They are derived
from the decorators instead: every class in ``backend/rest_api`` is scanned for
``@action(...)`` sites, base classes are resolved (``WorkflowTransitionsMixin``
is inherited by many ViewSets), and every site is materialised against the
canonical router prefix of its ViewSet (§5.4). A ``url_path`` that still
contains a regex keeps its raw pattern and is marked as such. The runtime
authority remains the generated OpenAPI document.

Included URLconfs
-----------------
``path("<mount>/", include(other_urlpatterns))`` mounts a *second* URLconf inside
the REST namespace. Those patterns are resolved one level deep and listed in
§5.3, so ``/api/v1/baselines/scope-preview/`` is verifiable instead of being
hidden behind its mount.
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
SIDEBAR_NAV_REL = (
    Path("frontend")
    / "src"
    / "components"
    / "NavigationShell"
    / "SidebarNavigation.tsx"
)
PRESET_VISIBILITY_REL = Path("frontend") / "src" / "types" / "workspace.ts"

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

#: Navigation entries that a *workspace flag* hides, independently of the preset
#: matrix. Authored because the sidebar evaluates the flag inline rather than
#: through ``PRESET_VISIBILITY`` — and asserted: the flag name and the route both
#: have to exist in the frontend source, otherwise generation fails.
UI_FLAG_GATES: tuple[tuple[str, str], ...] = (("/goals", "goals_enabled"),)

_CONVERTER_RE = re.compile(r"<(?:\w+:)?(?P<name>\w+)>")
_BRACED_RE = re.compile(r"\{[^}]*\}")
#: A router registration. Deliberately wider than the spelling used today: the
#: raw-string prefix is optional and the path may carry upper case, digits,
#: underscores and hyphens. The old, narrower pattern silently skipped a
#: ``router.register("widgets", ...)`` whose registration was correct Django —
#: and because completeness is computed from this very parse, the gate stayed
#: green while the collection was undocumented.
_ROUTER_RE = re.compile(
    r'^\s*router\.register\(\s*r?["\'](?P<path>[A-Za-z0-9_\-]+)["\']\s*,'
    r"\s*(?P<view>\w+)",
    re.MULTILINE,
)
#: Independent cross-check for ``_ROUTER_RE``: *every* call site, whatever it
#: looks like. A loop-based or otherwise dynamic registration matches this and
#: nothing else, so the two counts diverge and ``validate`` fails instead of
#: reporting a complete-looking page. Mirrors
#: ``generate_doc_counts._count_viewset_registrations``.
_ROUTER_SITE_RE = re.compile(r"^\s*router\.register\(", re.MULTILINE)
_PATH_RE = re.compile(r'^\s*path\(\s*"(?P<route>[^"]*)"', re.MULTILINE)
#: Start of the *next* route declaration — the end of the current call's window.
_NEXT_ROUTE_RE = re.compile(
    r"^[ \t]*(?:path|re_path)\(|^[ \t]*router\.register\(", re.MULTILINE
)
#: ``re_path(r"^api/v1/", ...)`` — the JSON-404 fallback and anything else
#: declared as a regular expression instead of a converter route.
_RE_PATH_RE = re.compile(r'^\s*re_path\(\s*r?"(?P<route>[^"]*)"', re.MULTILINE)
#: The handler is the first ``X.as_view()`` / ``include(...)`` after the route.
#: Matched separately because urls.py puts explanatory comments between the two
#: (``reviews/pending/`` does), which a single "route, view" regex would drop.
_VIEW_AFTER_RE = re.compile(
    r"(?:(?P<view>\w+)\.as_view|(?P<include>include)\(|(?P<raw>\w+\.site\.urls))"
)
_INCLUDE_TARGET_RE = re.compile(
    r"include\(\s*[\"']?(?P<target>[\w.]+)[\"']?\s*\)"
)
#: Fallback for a plain function handler: the first callable after the route.
_PLAIN_HANDLER_RE = re.compile(r"^,\s*(?P<func>[A-Za-z_][\w.]*)\s*[,)]")
#: ``from baseline.urls import urlpatterns as baseline_urlpatterns`` — links an
#: ``include(...)`` argument back to the module that declares the patterns.
_URLPATTERNS_IMPORT_RE = re.compile(
    r"^from\s+(?P<module>[\w.]+)\s+import\s+"
    r"(?:urlpatterns\s+as\s+(?P<alias>\w+)|(?P<plain>\w+))",
    re.MULTILINE,
)
#: The single place the REST API is mounted below the project URLconf. Derived
#: instead of hardcoded, and asserted against ``API_PREFIX``.
_REST_MOUNT_RE = re.compile(
    r'^\s*path\(\s*"(?P<mount>[^"]*)"\s*,\s*include\(\s*["\']rest_api\.urls["\']\s*\)',
    re.MULTILINE,
)
_TSX_COMMENT_RE = re.compile(r"\{\s*/\*.*?\*/\s*\}", re.S)
_FRONTEND_ROUTE_RE = re.compile(r"<Route\b(?P<attrs>[^>]{0,400})>", re.S)
_FRONTEND_PATH_RE = re.compile(r'path="(?P<path>[^"]+)"')
_FRONTEND_ELEMENT_RE = re.compile(r"element=\{<\s*(?P<element>[\w.]+)")
_NAV_ARRAY_RE = re.compile(r"NAV_ITEMS[^=]*=\s*\[(?P<body>.*?)^\];", re.S | re.MULTILINE)
_NAV_ITEM_RE = re.compile(r"\{(?P<body>[^{}]*path:[^{}]*)\}", re.S)
_NAV_PATH_RE = re.compile(r'path:\s*"(?P<path>[^"]+)"')
_NAV_FEATURE_RE = re.compile(r'feature:\s*"(?P<feature>[^"]+)"')
_NAV_REQUIRES_RE = re.compile(r'requires:\s*"(?P<requires>[^"]+)"')
_PRESET_VISIBILITY_BLOCK_RE = re.compile(
    r"PRESET_VISIBILITY[^=]*=\s*\{(?P<body>.*?)^\};", re.S | re.MULTILINE
)
_PRESET_BLOCK_RE = re.compile(
    r"^[ \t]*(?P<preset>\w+):\s*\{(?P<body>[^}]*)\}", re.MULTILINE
)
_VISIBILITY_ENTRY_RE = re.compile(
    r"^[ \t]*(?P<feature>\w+):\s*(?P<value>true|false)", re.MULTILINE
)
_CLASS_RE = re.compile(
    r"^class\s+(?P<name>\w+)\s*(?:\((?P<bases>[^)]*)\))?\s*:", re.MULTILINE
)
_ACTION_RE = re.compile(r"^[ \t]*@action\(", re.MULTILINE)
_DEF_AFTER_RE = re.compile(r"\bdef\s+(?P<name>\w+)\s*\(")
_METHOD_DEF_RE = re.compile(r"^[ \t]+def\s+(?P<name>\w+)\s*\(", re.MULTILINE)
_DETAIL_RE = re.compile(r"\bdetail\s*=\s*(?P<detail>True|False)")
_METHODS_RE = re.compile(r"\bmethods\s*=\s*\[(?P<methods>[^\]]*)\]")
_URL_PATH_RE = re.compile(r"\burl_path\s*=\s*r?[\"'](?P<url_path>[^\"']*)[\"']")
_WORKFLOW_BLOCK_RE = re.compile(
    r"^WORKFLOW_ITEM_TYPES\b[^=\n]*=\s*\((.*?)^\)", re.S | re.MULTILINE
)
#: Line-anchored on purpose: an entry that is commented out must not count as a
#: declared preset. The un-anchored form parsed ``# ("Adr", "adr_default"),``
#: as a real registration and made the page claim a preset that no longer
#: exists.
_PRESET_ENTRY_RE = re.compile(
    r'^[ \t]*\(\s*"(?P<item>[A-Za-z]+)"\s*,\s*"(?P<preset>[a-z_]+)"\s*\)',
    re.MULTILINE,
)
_TIER_BLOCK_RE = re.compile(
    r"^TIER_DRIVEN_ITEM_TYPES\b[^=\n]*=\s*\((.*?)\)", re.S | re.MULTILINE
)
_QUOTED_RE = re.compile(r'"(?P<value>[A-Za-z]+)"')
_ARTIFACT_MODELS_RE = re.compile(
    r"^ARTIFACT_TYPE_MODELS\b[^=\n]*=\s*\{(.*?)^\}", re.S | re.MULTILINE
)
_ARTIFACT_MODEL_ENTRY_RE = re.compile(
    r'^[ \t]*"(?P<type>[A-Za-z]+)"\s*:\s*\(\s*"(?P<app>[a-z_]+)"\s*,'
    r'\s*"(?P<model>[A-Za-z]+)"\s*\)',
    re.MULTILINE,
)


class CatalogError(RuntimeError):
    """A reference in the catalog does not resolve, or coverage is incomplete."""


# ---------------------------------------------------------------------------
# Source parsing — every helper is stdlib-only so the CI job needs no Django.
# ---------------------------------------------------------------------------
def _read(rel_path: Path) -> str:
    return (REPO_ROOT / rel_path).read_text(encoding="utf-8")


def _drop_comment_lines(text: str) -> str:
    """Drop whole-line ``#`` comments so a commented-out entry cannot parse.

    Line-based on purpose: only lines whose first non-space character is ``#``
    disappear, so a ``#`` inside a string literal stays untouched. Without this,
    a commented-out ``# ("Adr", "adr_default"),`` counted as a live preset.
    """
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


def parse_workflow_item_types(text: str) -> tuple[tuple[str, str], ...]:
    """Return ``((item_type, preset_key), ...)`` from ``item_types.py``."""
    block = _WORKFLOW_BLOCK_RE.search(_drop_comment_lines(text))
    if block is None:
        raise CatalogError(f"{ITEM_TYPES_REL.as_posix()} has no WORKFLOW_ITEM_TYPES block")
    return tuple(
        (match.group("item"), match.group("preset"))
        for match in _PRESET_ENTRY_RE.finditer(block.group(1))
    )


def parse_tier_driven_item_types(text: str) -> tuple[str, ...]:
    """Return the item types whose preset is the workspace's rigor tier."""
    block = _TIER_BLOCK_RE.search(_drop_comment_lines(text))
    if block is None:
        raise CatalogError(
            f"{ITEM_TYPES_REL.as_posix()} has no TIER_DRIVEN_ITEM_TYPES block"
        )
    return tuple(match.group("value") for match in _QUOTED_RE.finditer(block.group(1)))


def parse_artifact_backed_types(text: str) -> dict[str, tuple[str, str]]:
    """Return ``{artifact_type: (app_label, model)}`` from ``artifact_backing.py``."""
    block = _ARTIFACT_MODELS_RE.search(_drop_comment_lines(text))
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


def documented_path(collection: str, referenced: Iterable[str]) -> bool:
    """True when *collection* is named by at least one documented path.

    A collection whose routes are all ``@action`` routes (``/traceability/``) is
    documented by naming one of them; requiring the bare collection path would
    have claimed that a fully documented namespace is undocumented.
    """
    key = route_key(collection)
    return any(reference == key or reference.startswith(key) for reference in referenced)


@dataclass(frozen=True)
class RestEntry:
    """One route of the REST URLconf (or of a URLconf it includes)."""

    template: str  # as declared, converters intact
    view: str
    kind: str  # "router" | "alias" | "path" | "included"
    prefix: str = API_PREFIX

    @property
    def path(self) -> str:
        """Absolute path, e.g. ``/api/v1/requirements/``."""
        joined = self.prefix + "/" + self.template
        return joined if self.template else self.prefix + "/"

    @property
    def display(self) -> str:
        """Absolute path with converters as ``{name}`` — what §5 renders."""
        return self.prefix + "/" + display_route(self.template)


@dataclass(frozen=True)
class IncludedConf:
    """One ``path("<mount>/", include(<urlconf>))`` of the REST URLconf."""

    mount: str
    source: str
    routes: tuple[str, ...]


@dataclass(frozen=True)
class ActionRoute:
    """One route materialised from an ``@action`` decorator on a ViewSet."""

    path: str
    view: str
    methods: str
    owner: str  # the class the decorator is written in (mixin or ViewSet)
    regex: bool  # the url_path itself contains a regex segment


@dataclass(frozen=True)
class ActionDecl:
    """One ``@action`` site as written in a class body."""

    name: str  # the python method name
    url_path: str  # as declared, or derived from the method name
    detail: bool
    methods: tuple[str, ...]


@dataclass(frozen=True)
class ClassSource:
    """A parsed class of ``backend/rest_api`` (methods + action decorators)."""

    name: str
    bases: tuple[str, ...]
    methods: frozenset[str]
    actions: tuple[ActionDecl, ...]


def _handler_after(text: str, offset: int) -> str:
    """Return the handler named after a ``path("...")`` route, best effort."""
    window = _call_window(text, offset)
    match = _VIEW_AFTER_RE.search(window)
    if match is None:
        # A plain function view (``re_path(r"^api/v1/", api_not_found)``) has no
        # ``.as_view()`` and no ``include``; the first callable after the route
        # is the handler.
        plain = _PLAIN_HANDLER_RE.search(window)
        return plain.group("func") if plain is not None else "?"
    if match.group("include") is not None:
        target = _INCLUDE_TARGET_RE.search(window)
        return f"include({target.group('target')})" if target is not None else "include"
    return match.group("view") or match.group("raw") or "?"



def _call_window(text: str, offset: int) -> str:
    """Return the text of one ``path(...)`` call, starting at *offset*.

    Bounded by the next route declaration instead of a fixed character count: a
    fixed window reached into the *following* ``path()`` and made
    ``public/banners/login/`` look like an ``include(baseline_urlpatterns)``
    mount — which then produced a second, bogus "baselines" entry.
    """
    following = _NEXT_ROUTE_RE.search(text, offset)
    end = following.start() if following is not None else len(text)
    return text[offset:end]


def derive_api_prefix(service_urls_text: str) -> str:
    """Read the REST mount (``path("api/v1/", include("rest_api.urls"))``).

    The prefix used to be a hardcoded constant next to the URLconf that actually
    defines it; deriving it means a re-mount cannot leave the catalog pointing
    at the old namespace.
    """
    match = _REST_MOUNT_RE.search(service_urls_text)
    if match is None:
        raise CatalogError(
            f"{SERVICE_URLS_REL.as_posix()} mounts rest_api.urls nowhere — the "
            "catalog cannot know the REST prefix"
        )
    return "/" + match.group("mount").strip("/")


def _resolve_include_module(urls_text: str, target: str) -> str | None:
    """Map an ``include(<target>)`` argument to a module path, if it is one.

    ``include(router.urls)`` is not a separate URLconf file — the router's own
    routes are already parsed from the registrations — so it resolves to
    ``None``. Resolving nothing would silently hide a real URLconf, so a target
    that is neither an import alias nor an existing module is reported.
    """
    if "." in target:
        candidate = REPO_ROOT / "backend" / (target.replace(".", "/") + ".py")
        return target if candidate.exists() else None
    for match in _URLPATTERNS_IMPORT_RE.finditer(urls_text):
        if target in (match.group("alias"), match.group("plain")):
            return match.group("module")
    return None


def _include_patterns(module: str, mount_prefix: str) -> tuple[RestEntry, ...]:
    """Return the ``path()`` entries of an included URLconf, one level deep."""
    module_path = REPO_ROOT / "backend" / (module.replace(".", "/") + ".py")
    text = module_path.read_text(encoding="utf-8")
    return tuple(
        RestEntry(
            template=match.group("route"),
            view=_handler_after(text, match.end()),
            kind="included",
            prefix=mount_prefix.rstrip("/"),
        )
        for match in _PATH_RE.finditer(text)
        if match.group("route")
    )


def parse_rest_urlconf(
    text: str, prefix: str = API_PREFIX
) -> tuple[tuple[RestEntry, ...], tuple[IncludedConf, ...]]:
    """Return every route plus every resolvable ``include()`` of the URLconf.

    The included patterns become regular entries (kind ``included``) so they take
    part in reference validation and completeness, and are additionally reported
    as one :class:`IncludedConf` per mount so §5.3 can name the source URLconf.
    """
    entries: list[RestEntry] = []
    includes: list[IncludedConf] = []
    for match in _ROUTER_RE.finditer(text):
        name = match.group("path")
        kind = "alias" if name in REST_ALIASES else "router"
        entries.append(
            RestEntry(template=name + "/", view=match.group("view"), kind=kind, prefix=prefix)
        )
    for match in _PATH_RE.finditer(text):
        route = match.group("route")
        if route == "":
            # ``path("", include(router.urls))`` — the router mount itself.
            continue
        target_match = _INCLUDE_TARGET_RE.search(_call_window(text, match.end()))
        if target_match is not None:
            module = _resolve_include_module(text, target_match.group("target"))
            if module is not None:
                mount = prefix + "/" + route
                children = _include_patterns(module, mount)
                entries.extend(children)
                includes.append(
                    IncludedConf(
                        mount=mount,
                        source=module,
                        routes=tuple(child.display for child in children),
                    )
                )
                continue
        entries.append(
            RestEntry(
                template=route,
                view=_handler_after(text, match.end()),
                kind="path",
                prefix=prefix,
            )
        )
    return tuple(entries), tuple(includes)


def parse_regex_routes(text: str, prefix: str = API_PREFIX) -> tuple[tuple[str, str], ...]:
    """Return ``re_path`` declarations of the top-level URLconf.

    They are not ``path()`` routes and have no converter syntax, so they get
    their own rows (§7) instead of being silently dropped — ``re_path`` is how
    the JSON-404 fallback for unclaimed ``/api/v1/`` paths is mounted.
    """
    return tuple(
        (match.group("route"), _handler_after(text, match.end()))
        for match in _RE_PATH_RE.finditer(text)
    )


def parse_service_endpoints(text: str) -> tuple[tuple[str, str], ...]:
    """Return ``((path, view), ...)`` for the top-level service URLconf."""
    path_entries = [
        ("/" + match.group("route"), _handler_after(text, match.end()))
        for match in _PATH_RE.finditer(text)
        if match.group("route")
    ]
    regex_entries = [
        ("re_path " + match.group("route"), _handler_after(text, match.end()))
        for match in _RE_PATH_RE.finditer(text)
    ]
    return tuple(path_entries + regex_entries)


@dataclass(frozen=True)
class FrontendRoutes:
    """The shell's route table, split into the three buckets §2 reports.

    ``pages`` are plain authenticated page paths, ``templates`` are deep-link
    templates that carry a ``:param`` segment (``/requirements/:id``), and
    ``excluded`` are entries that are not a page a reader can open: the
    catch-alls, the public login route and the legacy redirects. Keeping the
    *raw* template is what makes a reference checkable — the collapsed form
    (``/requirements``) cannot be found in the source, and collapsing it early
    is how ``/diagrams/canvas`` (a template with ``:id``) came to look like a
    real page.
    """

    pages: tuple[str, ...]
    templates: tuple[str, ...]
    excluded: tuple[tuple[str, str], ...]
    raw: frozenset[str]


def parse_frontend_routes(text: str) -> FrontendRoutes:
    """Return all three route buckets of the authenticated shell."""
    pages: set[str] = set()
    templates: set[str] = set()
    excluded: dict[str, str] = {}
    raw: set[str] = set()
    # TSX comment blocks are stripped first: a route that is commented out is not
    # a route, and an un-anchored pattern would happily read it as one.
    for match in _FRONTEND_ROUTE_RE.finditer(_TSX_COMMENT_RE.sub("", text)):
        attrs = match.group("attrs")
        path_match = _FRONTEND_PATH_RE.search(attrs)
        if path_match is None:
            continue
        route = path_match.group("path")
        raw.add(route)
        element_match = _FRONTEND_ELEMENT_RE.search(attrs)
        element = element_match.group("element") if element_match else ""
        if route in {"*", "/*"}:
            excluded[route] = "Catch-all"
        elif element in {"LegacyRedirect", "Navigate"}:
            excluded[route] = "Redirect"
        elif route == "/login":
            excluded[route] = "public (Login)"
        elif ":" in route:
            templates.add(route)
        else:
            pages.add(route)
    return FrontendRoutes(
        pages=tuple(sorted(pages)),
        templates=tuple(sorted(templates)),
        excluded=tuple(sorted(excluded.items())),
        raw=frozenset(raw),
    )


@dataclass(frozen=True)
class NavGate:
    """A navigation entry that is not visible in every rigor preset."""

    route: str
    feature: str
    presets: tuple[str, ...]  # presets that keep the entry visible
    requires: str  # role gate ("admin"/"editor"), "" when there is none
    extra: str = ""  # workspace flag the entry additionally depends on


def parse_preset_visibility(text: str) -> dict[str, dict[str, bool]]:
    """Return ``{preset: {feature: visible}}`` from ``PRESET_VISIBILITY``."""
    block = _PRESET_VISIBILITY_BLOCK_RE.search(text)
    if block is None:
        raise CatalogError(
            f"{PRESET_VISIBILITY_REL.as_posix()} has no PRESET_VISIBILITY object"
        )
    visibility = {
        preset_match.group("preset"): {
            entry.group("feature"): entry.group("value") == "true"
            for entry in _VISIBILITY_ENTRY_RE.finditer(preset_match.group("body"))
        }
        for preset_match in _PRESET_BLOCK_RE.finditer(block.group("body"))
    }
    if not visibility:
        raise CatalogError(
            f"{PRESET_VISIBILITY_REL.as_posix()}: no preset block could be parsed"
        )
    return visibility


def parse_nav_gates(
    sidebar_text: str, visibility: Mapping[str, Mapping[str, bool]]
) -> tuple[NavGate, ...]:
    """Return every navigation entry whose visibility is conditional.

    Flow-preset visibility (``feature`` in ``PRESET_VISIBILITY``) and role gates
    (``requires``) are both read from the sidebar's own ``NAV_ITEMS`` table, so
    the "which preset hides this page" claim cannot go stale.
    """
    array = _NAV_ARRAY_RE.search(_TSX_COMMENT_RE.sub("", sidebar_text))
    if array is None:
        raise CatalogError(f"{SIDEBAR_NAV_REL.as_posix()} has no NAV_ITEMS array")
    gates: list[NavGate] = []
    for item in _NAV_ITEM_RE.finditer(array.group("body")):
        body = item.group("body")
        path_match = _NAV_PATH_RE.search(body)
        feature_match = _NAV_FEATURE_RE.search(body)
        if path_match is None or feature_match is None:
            continue
        feature = feature_match.group("feature")
        # A feature key that is *absent* from the matrix is visible: the resolver
        # in `WorkspaceContext.isFeatureVisible` falls through preset -> override
        # -> default `true`. Reading `.get(feature)` as "hidden" would have
        # claimed that /impact and /test-runs disappear in every preset.
        presets = tuple(
            sorted(
                preset
                for preset, flags in visibility.items()
                if flags.get(feature, True)
            )
        )
        requires_match = _NAV_REQUIRES_RE.search(body)
        requires = requires_match.group("requires") if requires_match else ""
        if len(presets) == len(visibility) and not requires:
            continue
        gates.append(
            NavGate(route=path_match.group("path"), feature=feature, presets=presets, requires=requires)
        )
    return tuple(gates)


def parse_viewset_classes(paths: Iterable[Path]) -> dict[str, ClassSource]:
    """Parse every class of ``backend/rest_api`` for methods and ``@action``s.

    Stdlib only: the class span is the text between one ``^class`` line and the
    next, which is enough because these modules declare one class per level.
    Inheritance is resolved separately (:func:`_lineage`), because
    ``WorkflowTransitionsMixin`` carries three actions that many ViewSets never
    repeat.
    """
    sources: dict[str, ClassSource] = {}
    for path in paths:
        text = path.read_text(encoding="utf-8")
        spans = list(_CLASS_RE.finditer(text))
        for index, match in enumerate(spans):
            end = spans[index + 1].start() if index + 1 < len(spans) else len(text)
            body = text[match.start():end]
            sources[match.group("name")] = ClassSource(
                name=match.group("name"),
                bases=tuple(
                    base.strip().split(".")[-1]
                    for base in (match.group("bases") or "").split(",")
                    if base.strip()
                ),
                methods=frozenset(
                    definition.group("name")
                    for definition in _METHOD_DEF_RE.finditer(body)
                ),
                actions=_parse_action_decls(body),
            )
    return sources


def _parse_action_decls(body: str) -> tuple[ActionDecl, ...]:
    """Return one :class:`ActionDecl` per ``@action`` decorator in *body*."""
    declarations: list[ActionDecl] = []
    for match in _ACTION_RE.finditer(body):
        # The decorator's kwargs may span several lines, so the argument list is
        # scanned with a parenthesis depth counter instead of a regex.
        depth = 0
        cursor = match.end() - 1
        while cursor < len(body):
            char = body[cursor]
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    break
            cursor += 1
        kwargs = body[match.end() - 1: cursor + 1]
        definition = _DEF_AFTER_RE.search(body, cursor)
        if definition is None:
            raise CatalogError(f"@action without a method definition: {kwargs[:60]}")
        name = definition.group("name")
        detail_match = _DETAIL_RE.search(kwargs)
        methods_match = _METHODS_RE.search(kwargs)
        url_path_match = _URL_PATH_RE.search(kwargs)
        declarations.append(
            ActionDecl(
                name=name,
                url_path=(
                    url_path_match.group("url_path")
                    if url_path_match
                    else name.replace("_", "-")
                ),
                detail=bool(detail_match and detail_match.group("detail") == "True"),
                methods=tuple(
                    part.strip().strip("\"'")
                    for part in (
                        methods_match.group("methods") if methods_match else ""
                    ).split(",")
                    if part.strip()
                ),
            )
        )
    return tuple(declarations)


def _lineage(sources: Mapping[str, ClassSource], name: str) -> list[str]:
    """Return *name* followed by its base classes that this module knows."""
    order: list[str] = []
    queue = [name]
    while queue:
        current = queue.pop(0)
        if current in order or current not in sources:
            continue
        order.append(current)
        queue.extend(sources[current].bases)
    return order


def materialize_action_routes(
    sources: Mapping[str, ClassSource],
    collections: Sequence[tuple[str, str]],
) -> tuple[ActionRoute, ...]:
    """Turn every ``@action`` site into the absolute route it serves.

    ``collections`` is ``(prefix, view_name)`` for every canonical router
    registration. Legacy aliases are skipped: they spell the same routes a second
    time, and a doubled row teaches nothing.
    """
    by_view: dict[str, list[str]] = {}
    for prefix, view in collections:
        by_view.setdefault(view, []).append(prefix)
    routes: list[ActionRoute] = []
    for view in sorted(by_view):
        for prefix in by_view[view]:
            seen: set[tuple[str, str]] = set()
            for owner in _lineage(sources, view):
                for decl in sources[owner].actions:
                    if (decl.name, decl.url_path) in seen:
                        continue
                    seen.add((decl.name, decl.url_path))
                    routes.append(
                        ActionRoute(
                            path=(
                                prefix
                                + ("{pk}/" if decl.detail else "")
                                + decl.url_path.strip("/")
                                + "/"
                            ),
                            view=view,
                            methods=",".join(decl.methods),
                            owner=owner,
                            regex="(?P<" in decl.url_path,
                        )
                    )
    return tuple(sorted(routes, key=lambda route: route.path))



def load_manifest(path: Path | None = None) -> dict:
    """Read the canonical MCP tool manifest."""
    target = path or (REPO_ROOT / MANIFEST_REL)
    return json.loads(target.read_text(encoding="utf-8"))


def group_tools(manifest: Mapping[str, object]) -> dict[str, list[str]]:
    """Return ``{prefix: [tool_name, ...]}`` with both sides sorted.

    A tool name without a dot has no group and would silently fold into a
    ``""`` bucket (making the group count wrong rather than failing), so it is
    rejected — the same guard ``scripts/generate_mcp_surface_table.py`` applies.
    """
    groups: dict[str, list[str]] = {}
    for tool in manifest["tools"]:  # type: ignore[index]
        name = tool["name"]
        prefix, separator, _rest = name.partition(".")
        if not separator or not prefix:
            raise CatalogError(
                f"{MANIFEST_REL.as_posix()}: tool {name!r} has no '<group>.<tool>' form"
            )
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
    EntityRow(
        "WorkflowDefinition",
        "/api/v1/workflows/",
        "",
        "per-workspace state machine; the MCP group `workflow_default` edits the "
        "tenant-wide defaults, not this row (§4 WF-02)",
    ),
    EntityRow("ApiKey", "/api/v1/api-keys/", "", "credential for REST and MCP"),
    EntityRow("User", "/api/v1/users/", "user", "tenant member; roles per workspace"),
    EntityRow(
        "MemoryEntry",
        "/api/v1/memory/me/",
        "memory",
        "workspace/user/artifact tier on pgvector; no workflow, no backing artifact",
    ),
    EntityRow(
        "QualityAssessment",
        "/api/v1/workspaces/{workspace_id}/quality/assess/",
        "quality",
        "advisory LLM verdict; written by the assess action",
    ),
    EntityRow(
        "PromptTemplate",
        "/api/v1/prompt-templates/",
        "prompt_template",
        "versioned slot per tenant and workspace",
    ),
    EntityRow(
        "PromptVariable",
        "/api/v1/prompt-variables/",
        "prompt_variable",
        "config/data variable of the prompt layer",
    ),
    EntityRow(
        "PreferenceValue",
        "/api/v1/preference-values/registry/",
        "preference",
        "user < workspace < global resolution",
    ),
    EntityRow(
        "AttributeDefinition",
        "/api/v1/attribute-defaults/",
        "attribute_definition",
        "global default + workspace override per item type",
    ),
    EntityRow(
        "AttributeCatalogEntry",
        "/api/v1/attribute-catalog/",
        "attribute_catalog",
        "reusable attribute block",
    ),
)

FUNCTION_AREAS: tuple[FunctionArea, ...] = (
    FunctionArea(
        "A1",
        "Requirements & Needs",
        (
            FunctionRow(
                "RQ-01",
                "Requirement lifecycle & versioning",
                "CRUD, workflow state, optimistic locking, field diff, revision history and the release transition for requirements.",
                ("/api/v1/requirements/", "/api/v1/requirements/{pk}/history/",
                 "/api/v1/requirements/{pk}/diff/", "/api/v1/requirements/{pk}/versions/",
                 "/api/v1/requirements/{pk}/transitions/",
                 "/api/v1/requirements/{pk}/workflow-history/",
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
                "Parent/child cascade with derived V-model level, plus next-level decomposition drafts, their accept step and the workspace-wide consistency check.",
                ("/api/v1/requirements/",
                 "/api/v1/requirements/{pk}/decompose-next-level/",
                 "/api/v1/requirements/{pk}/decompose-next-level/accept/",
                 "/api/v1/requirements/{pk}/derive/",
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
                "Need CRUD and the derivation of system requirements from a need, including the accept step and the validation-coverage report.",
                ("/api/v1/needs/", "/api/v1/workspaces/{workspace_pk}/needs/",
                 "/api/v1/needs/{pk}/derive-requirements/",
                 "/api/v1/needs/{pk}/derive-requirements/accept/",
                 "/api/v1/needs/validation-coverage/"),
                ("needs",),
                ("/needs",),
                ("backend/rest_api/tests/test_stakeholder_need_viewset_rest.py",
                 "backend/rest_api/tests/test_need_derive_requirements_accept_1095.py",
                 "backend/mcp_server/tests/test_needs_tool_group_dispatch.py"),
            ),
            FunctionRow(
                "RQ-04",
                "Requirement bundle export",
                "Every requirement allocated to an architecture subtree, optionally LLM-compressed. Query parameters: `depth`, `filter_mode`, `fields`, `output_format` (the MCP twin calls it `format`), `mode=compressed`, `async`; a compressed run answers a task id for the polling route.",
                ("/api/v1/architecture/{element_id}/requirement-bundle/",
                 "/api/v1/attribute-schema/",
                 "/api/v1/bundle-compression-status/{task_id}/"),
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
                ("/api/v1/groups/", "/api/v1/allocations/",
                 "/api/v1/requirements/{pk}/allocation/",
                 "/api/v1/requirements/{pk}/acceptance-criteria/",
                 "/api/v1/requirements/{pk}/acceptance-criteria/(?P<index>\\d+)/"),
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
                "Single-root ordered element tree with re-parenting, field diff, version list, allocation coverage and the ADR-028 release cascade.",
                ("/api/v1/architecture/", "/api/v1/architecture/{pk}/diff/",
                 "/api/v1/architecture/{pk}/versions/",
                 "/api/v1/architecture/{pk}/allocation-coverage/",
                 "/api/v1/architecture/{element_id}/release/",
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
                "ICD contract revisions with direction, pre/postconditions, invariants and structured parameters; similar-ICD lookup and the workflow transitions.",
                ("/api/v1/icds/", "/api/v1/icds/{pk}/parameters/",
                 "/api/v1/icds/{pk}/parameters/(?P<parameter_id>[0-9a-fA-F-]{36})/",
                 "/api/v1/icds/{pk}/similar/", "/api/v1/icds/{pk}/diff/",
                 "/api/v1/icds/{pk}/versions/"),
                ("icd",),
                ("/icds",),
                ("backend/rest_api/tests/test_icd_views.py",
                 "backend/icd/tests/test_icd_parameter_service.py",
                 "backend/mcp_server/tests/test_icd_tools.py"),
            ),
            FunctionRow(
                "AR-04",
                "Diagrams",
                "Immutable diagram versions for block/flow/context/canvas/mermaid/node-graph payloads, incl. canvas strokes, mermaid source/preview and the version diff.",
                ("/api/v1/diagrams/", "/api/v1/diagrams/{pk}/canvas-strokes/",
                 "/api/v1/diagrams/{pk}/mermaid-source/", "/api/v1/diagrams/{pk}/mermaid-preview/",
                 "/api/v1/diagrams/{pk}/diff/", "/api/v1/diagrams/{pk}/versions/"),
                ("diagram",),
                ("/diagrams", "/diagrams/:id/canvas", "/diagrams/:id/mermaid",
                 "/diagrams/:id/graph"),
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
                "Graph queries over TraceLinks: `impact`, `path`, `cycles` and `resolve`. "
                "Requirement coverage, validation coverage and the VCRM export are "
                "**MCP-only by design** (`traceability.coverage`, `traceability.vcrm`); "
                "the REST namespace has actions but no list/retrieve, so there is no "
                "REST endpoint for them.",
                ("/api/v1/traceability/impact/", "/api/v1/traceability/path/",
                 "/api/v1/traceability/cycles/", "/api/v1/traceability/resolve/"),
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
                "Generic artifact access: tree, move, baseline membership, server-side table query, filtered bulk edit and bulk transition.",
                ("/api/v1/artifacts/", "/api/v1/artifacts/bulk-update/",
                 "/api/v1/artifacts/bulk-transition/", "/api/v1/artifacts/table/",
                 "/api/v1/artifacts/{pk}/move/", "/api/v1/artifacts/{pk}/baseline-membership/",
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
                "TestCase CRUD with Given/When/Then steps, scenario kind, AI-origin review flag, requirement linking, version diff and the review toggle.",
                ("/api/v1/test-cases/", "/api/v1/test-cases/{pk}/review/",
                 "/api/v1/test-cases/{pk}/diff/", "/api/v1/test-cases/{pk}/versions/"),
                ("test",),
                ("/testcases",),
                ("backend/application/tests/test_test_service.py",
                 "backend/rest_api/tests/test_testcase_status_lowercase_453.py",
                 "backend/mcp_server/tests/test_test_case_tool_group_dispatch.py"),
            ),
            FunctionRow(
                "TE-02",
                "Test run execution",
                "Test runs with per-test-case result rows, bulk result reporting, the derived aggregate status and the close/complete transitions.",
                ("/api/v1/test-runs/", "/api/v1/test-runs/{pk}/results/",
                 "/api/v1/test-runs/{pk}/results/bulk/",
                 "/api/v1/test-runs/{pk}/complete/", "/api/v1/test-runs/{pk}/close/"),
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
                "Immutable snapshots in three scopes, structural comparison (`baselines/diff/`), the operator-scope preview from the included URLconf, an additive rollback preview and tag maintenance.",
                ("/api/v1/baselines/", "/api/v1/baselines/diff/",
                 "/api/v1/baselines/scope-preview/",
                 "/api/v1/baselines/{pk}/rollback-preview/",
                 "/api/v1/baselines/{pk}/tags/",
                 "/api/v1/workspaces/{workspace_pk}/baselines/"),
                ("baseline",),
                ("/baselines",),
                ("backend/rest_api/tests/test_baseline_views.py",
                 "backend/baseline/tests/test_diff_value_based_398.py",
                 "backend/mcp_server/tests/test_baseline_tool_group.py"),
            ),
            FunctionRow(
                "BL-02",
                "Baseline gates & per-finding waivers",
                "Blocking SE-Auditor findings stop a baseline unless individually waived with a written reason; the purge path deletes a baseline, the rollback request routes a restore through the CCB.",
                ("/api/v1/baselines/", "/api/v1/baselines/{pk}/purge/",
                 "/api/v1/baselines/{pk}/rollback-request/",
                 "/api/v1/baselines/{pk}/rollback/", "/api/v1/audit/rules/"),
                ("baseline", "audit"),
                ("/baselines",),
                ("backend/application/tests/test_baseline_gate_waivers_821.py",
                 "backend/rest_api/tests/test_baseline_audit_gate_override_513.py"),
            ),
            FunctionRow(
                "CC-01",
                "Change requests & impact analysis",
                "CCB-style change control with a change set, the graph-walk impact analysis (`analyze-impact/`), the approver impact context and the per-finding dispositions.",
                ("/api/v1/change-requests/", "/api/v1/change-requests/{pk}/analyze-impact/",
                 "/api/v1/change-requests/{pk}/impact-context/",
                 "/api/v1/change-requests/{pk}/impact-findings/",
                 "/api/v1/change-requests/{pk}/impact-runs/(?P<run_id>[^/.]+)/",
                 "/api/v1/change-requests/{pk}/transition/",
                 "/api/v1/change-requests/{pk}/transitions/"),
                ("change_request",),
                ("/change-requests/:id",),
                ("backend/rest_api/tests/test_change_request_api.py",
                 "backend/application/tests/test_change_impact_service.py",
                 "backend/mcp_server/tests/test_change_request_analyze_impact_tool.py"),
            ),
            FunctionRow(
                "CC-02",
                "Review milestones",
                "Planned formal reviews (SRR/PDR/CDR/TRR/ORR) with an optional baseline binding (`bind-baseline/`), a frozen audit snapshot (`record-audit/`) and a hard delete.",
                ("/api/v1/milestones/", "/api/v1/milestones/{pk}/bind-baseline/",
                 "/api/v1/milestones/{pk}/record-audit/"),
                ("milestone",),
                ("/baselines",),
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
                "Durable open proposals from capture or AI runs; a human accepts or rejects each one. Rendered inside the reviews page.",
                ("/api/v1/suggestions/", "/api/v1/suggestions/capture/",
                 "/api/v1/suggestions/{suggestion_id}/accept/",
                 "/api/v1/suggestions/{suggestion_id}/reject/"),
                ("suggestion",),
                ("/reviews",),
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
                "Per-workspace state machines (states and transitions), allowed-transition listing, gated transitions and the outdate/reactivate escape hatch on every workflow-backed entity.",
                ("/api/v1/workflows/", "/api/v1/workflows/definition/",
                 "/api/v1/workflows/definition/states/",
                 "/api/v1/workflows/definition/states/(?P<state_id>[^/]+)/",
                 "/api/v1/workflows/definition/transitions/",
                 "/api/v1/workflows/definition/transitions/(?P<transition_id>[^/]+)/",
                 "/api/v1/workflows/definition/initialize/",
                 "/api/v1/workflows/definition/reset/",
                 "/api/v1/requirements/{pk}/transitions/",
                 "/api/v1/requirements/{pk}/reactivate/"),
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
                "LLM drafts as REST endpoints: needs→requirements (with accept), requirement decomposition (with accept), architecture suggestion, test-case derivation, risks from an architecture element, ADRs from free text and glossary terms from the workspace.",
                ("/api/v1/needs/{pk}/derive-requirements/",
                 "/api/v1/needs/{pk}/derive-requirements/accept/",
                 "/api/v1/requirements/{pk}/decompose-next-level/",
                 "/api/v1/requirements/{pk}/decompose-next-level/accept/",
                 "/api/v1/requirements/{pk}/suggest-architecture/",
                 "/api/v1/requirements/{pk}/derive-testcase/",
                 "/api/v1/architecture/{pk}/derive-risks/",
                 "/api/v1/adrs/derive-from-decision/",
                 "/api/v1/glossary/derive/"),
                ("ai_derivation",),
                ("/requirements", "/needs", "/architecture"),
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
                "Markdown document artifact with numbered chapters, per-field edit locks, a freeze on release, the reading view, version diff and the projection sighting (adopt / confirm-projection).",
                ("/api/v1/documents/", "/api/v1/documents/{pk}/view/",
                 "/api/v1/documents/{pk}/diff/", "/api/v1/documents/{pk}/versions/",
                 "/api/v1/documents/{pk}/projection/", "/api/v1/documents/{pk}/adopt/",
                 "/api/v1/documents/{pk}/confirm-projection/",
                 "/api/v1/documents/projection-status/"),
                ("document",),
                ("/documents",),
                ("backend/rest_api/tests/test_document_views.py",
                 "backend/application/tests/test_document_service.py",
                 "backend/mcp_server/tests/test_document_tool_group.py"),
            ),
            FunctionRow(
                "DC-02",
                "Work items",
                "Progress-bearing nodes inside a document, with resume hints, blocked reason, a tier-driven workflow and the diff/version read. Rendered inside the reading view of a document.",
                ("/api/v1/work-items/", "/api/v1/work-items/resume/",
                 "/api/v1/work-items/{pk}/transition/", "/api/v1/work-items/{pk}/diff/",
                 "/api/v1/work-items/{pk}/versions/"),
                ("work_item",),
                ("/documents/:id",),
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
                "Lexical, full-text and embedding search across artifact types, RRF-fused, with an absolute relevance score. The surface is the shell's search overlay, not a page of its own.",
                ("/api/v1/search/",),
                ("artifact",),
                ("frontend/src/components/NavigationShell/SidebarNavigation.tsx#GlobalSearch",),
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
                "Term catalog with version-pinned reference tokens (resolve / insert / upgrade-to-head) and the LLM derivation of terms from a workspace.",
                ("/api/v1/glossary/", "/api/v1/glossary/references/resolve/",
                 "/api/v1/glossary/references/insert/",
                 "/api/v1/glossary/references/upgrade-to-head/",
                 "/api/v1/glossary/{pk}/diff/", "/api/v1/glossary/derive/"),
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
                "Lineage-versioned goals and the approved-goal aggregate (MainGoal) that summarizes a workspace, incl. the current/main-goal read, generation and the approve gate.",
                ("/api/v1/goals/", "/api/v1/goals/{pk}/outdate/",
                 "/api/v1/goals/{pk}/reactivate/", "/api/v1/main-goals/",
                 "/api/v1/main-goals/current/", "/api/v1/main-goals/generate/",
                 "/api/v1/main-goals/{pk}/approve/"),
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
                "Architecture decision records with the supersede link, derive-from-decision, the workflow states and the diff/version read.",
                ("/api/v1/adrs/", "/api/v1/adrs/{pk}/supersede/",
                 "/api/v1/adrs/{pk}/diff/", "/api/v1/adrs/{pk}/versions/",
                 "/api/v1/adrs/derive-from-decision/"),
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
                "Guided elicitation sessions (single- or multi-artifact) driven turn by turn: answer, chat, state, grounding, propose, set_target, formalize and abandon.",
                ("/api/v1/interviews/", "/api/v1/interviews/{pk}/answer/",
                 "/api/v1/interviews/{pk}/chat/", "/api/v1/interviews/{pk}/state/",
                 "/api/v1/interviews/{pk}/grounding/", "/api/v1/interviews/{pk}/propose/",
                 "/api/v1/interviews/{pk}/set_target/",
                 "/api/v1/interviews/{pk}/formalize/", "/api/v1/interviews/{pk}/abandon/",
                 "/api/v1/interviews/by-artifact/(?P<artifact_id>[^/.]+)/"),
                ("interview",),
                ("/interviews", "/interviews/:id"),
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
                "Tenant user lifecycle, tenant-admin grants, workspace lifecycle and member role suspend/reactivate, plus the workspace governance reads and the lifecycle actions (`overview/`, `tree/`, `tiers/`, `locks/`, `preset/`, `clone/`, `close/`, `reactivate/`).",
                ("/api/v1/users/", "/api/v1/users/{pk}/activate/", "/api/v1/users/{pk}/deactivate/",
                 "/api/v1/users/{pk}/tenant-admin/", "/api/v1/workspaces/",
                 "/api/v1/workspaces/overview/", "/api/v1/workspaces/{pk}/tree/",
                 "/api/v1/workspaces/{pk}/tiers/", "/api/v1/workspaces/{pk}/locks/",
                 "/api/v1/workspaces/{pk}/preset/", "/api/v1/workspaces/{pk}/clone/",
                 "/api/v1/workspaces/{pk}/close/", "/api/v1/workspaces/{pk}/reactivate/",
                 "/api/v1/workspaces/{workspace_id}/members/",
                 "/api/v1/workspaces/{workspace_id}/members/{user_id}/suspend/",
                 "/api/v1/workspaces/{workspace_id}/members/{user_id}/reactivate/"),
                ("user", "workspace"),
                ("/user-management", "/settings"),
                ("backend/rest_api/tests/test_user_management_views.py",
                 "backend/auth_tenancy/tests/test_workspace_members_mutations.py",
                 "backend/mcp_server/tests/test_users_tool_group.py"),
            ),
            FunctionRow(
                "OP-04",
                "SE metrics",
                "Registered metric catalog and the cached per-workspace computation with a volatility timeframe.",
                ("/api/v1/metrics/", "/api/v1/metrics/catalog/"),
                ("metrics",),
                ("/metrics",),
                ("backend/rest_api/tests/test_metrics_views.py",
                 "backend/se_metrics/tests/test_registry_1265.py",
                 "backend/mcp_server/tests/test_metrics_tool_group.py"),
            ),
            FunctionRow(
                "OP-05",
                "PDF report & allocation view",
                "Server-rendered PDF report for a workspace (`?layout=...`, reportlab) and the flat allocation view the connection view renders its cards from.",
                ("/api/v1/workspaces/{pk}/reports/pdf/",
                 "/api/v1/workspaces/{pk}/allocation-view/"),
                (),
                ("/connections",),
                ("backend/rest_api/tests/test_pdf_report_endpoint.py",
                 "backend/application/tests/test_allocation_view.py",
                 "backend/rest_api/tests/test_page_size_semantics_2361.py"),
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
    included_confs: tuple[IncludedConf, ...]
    service_endpoints: tuple[tuple[str, str], ...]
    frontend_routes: FrontendRoutes
    mcp_groups: dict[str, list[str]]
    action_routes: tuple[ActionRoute, ...]
    nav_gates: tuple[NavGate, ...]
    preset_visibility: dict[str, dict[str, bool]]
    router_sites: int
    class_sources: Mapping[str, ClassSource]
    api_prefix: str = API_PREFIX
    entities: tuple[EntityRow, ...] = ENTITY_ROWS
    areas: tuple[FunctionArea, ...] = FUNCTION_AREAS
    problems: list[str] = field(default_factory=list)

    # -- lookups ----------------------------------------------------------
    @property
    def rest_keys(self) -> frozenset[str]:
        """Every declared route, converter-collapsed, for reference matching.

        Includes the ``@action`` routes, because a row that names one is as
        verifiable as a row that names a URLconf entry — it just has to resolve
        against the decorator parse instead of the ``path()`` list.
        """
        return frozenset(
            route_key(entry.path) for entry in self.rest_entries
        ) | frozenset(route_key(route.path) for route in self.action_routes)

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
    def canonical_registrations(self) -> tuple[tuple[str, str], ...]:
        """``(prefix, view_name)`` for every canonical (non-alias) registration."""
        return tuple(
            (entry.path, entry.view)
            for entry in self.rest_entries
            if entry.kind == "router"
        )

    @property
    def action_decorator_sites(self) -> int:
        """``@action`` sites as written (a mixin's site is one site)."""
        return sum(len(source.actions) for source in self.class_sources.values())

    @property
    def action_viewsets(self) -> tuple[str, ...]:
        return tuple(sorted({route.view for route in self.action_routes}))

    @property
    def inherited_action_routes(self) -> tuple[ActionRoute, ...]:
        """Action routes whose decorator lives in a base class, not the ViewSet."""
        return tuple(route for route in self.action_routes if route.view != route.owner)

    @property
    def tool_count(self) -> int:
        return sum(len(names) for names in self.mcp_groups.values())


def _rest_source_files() -> tuple[Path, ...]:
    """Every non-test module of ``backend/rest_api``."""
    root = REPO_ROOT / "backend" / "rest_api"
    return tuple(
        sorted(
            path
            for path in root.rglob("*.py")
            if "tests" not in path.relative_to(root).parts
        )
    )


def build_catalog() -> Catalog:
    """Read every source and return the derived catalog (with problems)."""
    workflow_presets = parse_workflow_item_types(_read(ITEM_TYPES_REL))
    tier_driven = parse_tier_driven_item_types(_read(ITEM_TYPES_REL))
    artifact_backed = parse_artifact_backed_types(_read(ARTIFACT_BACKING_REL))
    service_text = _read(SERVICE_URLS_REL)
    api_prefix = derive_api_prefix(service_text)
    rest_text = _read(REST_URLS_REL)
    rest_entries, included_confs = parse_rest_urlconf(rest_text, api_prefix)
    service_endpoints = parse_service_endpoints(service_text)
    frontend_routes = parse_frontend_routes(_read(FRONTEND_ROUTES_REL))
    preset_visibility = parse_preset_visibility(_read(PRESET_VISIBILITY_REL))
    nav_gates = _nav_gates(
        _read(SIDEBAR_NAV_REL), preset_visibility, frontend_routes
    )
    mcp_groups = group_tools(load_manifest())
    class_sources = parse_viewset_classes(_rest_source_files())
    action_routes = materialize_action_routes(
        class_sources,
        tuple(
            (entry.path, entry.view)
            for entry in rest_entries
            if entry.kind == "router"
        ),
    )

    catalog = Catalog(
        workflow_presets=workflow_presets,
        tier_driven=tier_driven,
        artifact_backed=artifact_backed,
        rest_entries=rest_entries,
        included_confs=included_confs,
        service_endpoints=service_endpoints,
        frontend_routes=frontend_routes,
        mcp_groups=mcp_groups,
        action_routes=action_routes,
        nav_gates=nav_gates,
        preset_visibility=preset_visibility,
        router_sites=len(_ROUTER_SITE_RE.findall(rest_text)),
        class_sources=class_sources,
        api_prefix=api_prefix,
    )
    catalog.problems = validate(catalog)
    return catalog


def _nav_gates(
    sidebar_text: str,
    visibility: Mapping[str, Mapping[str, bool]],
    routes: FrontendRoutes,
) -> tuple[NavGate, ...]:
    """Merge the derived preset/role gates with the asserted workspace-flag ones."""
    gates = {gate.route: gate for gate in parse_nav_gates(sidebar_text, visibility)}
    for route, flag in UI_FLAG_GATES:
        if flag not in sidebar_text:
            raise CatalogError(
                f"UI_FLAG_GATES names {flag!r}, which does not occur in "
                f"{SIDEBAR_NAV_REL.as_posix()} — the gate claim cannot be verified"
            )
        if route not in routes.raw:
            raise CatalogError(
                f"UI_FLAG_GATES names {route!r}, which is not a route in "
                f"{FRONTEND_ROUTES_REL.as_posix()}"
            )
        existing = gates.get(route)
        gates[route] = NavGate(
            route=route,
            feature=existing.feature if existing else "",
            presets=existing.presets if existing else tuple(sorted(visibility)),
            requires=existing.requires if existing else "",
            extra=flag,
        )
    return tuple(sorted(gates.values(), key=lambda gate: gate.route))


def validate(catalog: Catalog) -> list[str]:
    """Return every unresolved reference and every coverage gap."""
    problems: list[str] = []
    rest_keys = catalog.rest_keys
    collections = set(catalog.canonical_collections)
    groups = set(catalog.mcp_groups)
    ui_routes = catalog.frontend_routes

    # -- the parser must see every registration it claims to see ----------
    parsed_registrations = len(
        [entry for entry in catalog.rest_entries if entry.kind in {"router", "alias"}]
    )
    if catalog.router_sites != parsed_registrations:
        problems.append(
            f"{REST_URLS_REL.as_posix()} has {catalog.router_sites} "
            f"router.register( call site(s) but only {parsed_registrations} could "
            "be parsed — a dynamically registered collection would be documented "
            "nowhere while the completeness check stayed green"
        )
    if catalog.api_prefix != API_PREFIX:
        problems.append(
            f"the REST mount is {catalog.api_prefix!r} but API_PREFIX is "
            f"{API_PREFIX!r} — update the module constant so the catalog and the "
            "URLconf agree"
        )

    # -- entity table -----------------------------------------------------
    for row in catalog.entities:
        if route_key(row.rest) not in rest_keys:
            problems.append(
                f"entity {row.entity}: REST path {row.rest} is not declared in "
                f"{REST_URLS_REL.as_posix()} and is not an @action route"
            )
        if row.mcp_prefix and row.mcp_prefix not in groups:
            problems.append(
                f"entity {row.entity}: MCP group {row.mcp_prefix!r} is not in the manifest"
            )

    # -- every workflow-tracked type owns a §3 row ------------------------
    tabulated = {row.entity for row in catalog.entities}
    for item, preset in catalog.workflow_presets:
        if item not in tabulated:
            problems.append(
                f"workflow item type {item} (preset {preset!r}) has no §3 row — "
                "a documented area mention is not a table row a reader can verify"
            )
    for item in catalog.tier_driven:
        if item not in tabulated:
            problems.append(f"tier-driven item type {item} has no §3 row")

    # -- function areas ---------------------------------------------------
    for area in catalog.areas:
        for row in area.rows:
            for rest in row.rest:
                if route_key(rest) not in rest_keys:
                    problems.append(
                        f"{row.fid} {row.name}: REST path {rest} is neither declared in "
                        f"{REST_URLS_REL.as_posix()} nor an @action route"
                    )
            for prefix in row.mcp:
                if prefix not in groups:
                    problems.append(
                        f"{row.fid} {row.name}: MCP group {prefix!r} is not in the manifest"
                    )
            for route in row.ui:
                problems.extend(_ui_problem(row.fid, row.name, route, ui_routes))
            for check in row.checks:
                if not (REPO_ROOT / check).exists():
                    problems.append(
                        f"{row.fid} {row.name}: verification pointer {check} does not exist"
                    )

    # -- the sidebar and the route table describe the same surface ---------
    for gate in catalog.nav_gates:
        if gate.route not in ui_routes.raw:
            problems.append(
                f"navigation entry {gate.route} is gated in "
                f"{SIDEBAR_NAV_REL.as_posix()} but is not a route in "
                f"{FRONTEND_ROUTES_REL.as_posix()}"
            )

    # -- completeness: nothing may exist undocumented ----------------------
    referenced_collections = {route_key(row.rest) for row in catalog.entities}
    for area in catalog.areas:
        for row in area.rows:
            referenced_collections.update(route_key(rest) for rest in row.rest)
    undocumented = sorted(
        path
        for path in collections
        if not documented_path(path, referenced_collections)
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


def _ui_problem(fid: str, name: str, entry: str, ui_routes: FrontendRoutes) -> list[str]:
    """Resolve one ``ui`` entry: a raw route template or a ``file#Symbol`` surface.

    A route must appear **verbatim** in the shell's ``<Route path=...>`` table —
    which is why the raw template is kept instead of a collapsed key — and must
    not be one of the excluded entries (catch-all, login, redirect). Anything
    that is not a route is a ``<file>#<Symbol>`` pair for a surface rendered by
    the shell but not addressable by URL (the global search overlay), and is
    resolved against that file.
    """
    if entry.startswith("/"):
        if entry in ui_routes.raw:
            if entry in dict(ui_routes.excluded):
                return [
                    f"{fid} {name}: UI entry {entry} is not a page ("
                    f"{dict(ui_routes.excluded)[entry]}) and must not be listed as one"
                ]
            return []
        return [
            f"{fid} {name}: UI route {entry} does not appear literally in "
            f"{FRONTEND_ROUTES_REL.as_posix()}"
        ]
    path_part, _, symbol = entry.partition("#")
    target = REPO_ROOT / path_part
    if not symbol or not target.exists():
        return [f"{fid} {name}: UI surface {entry} does not resolve to <file>#<symbol>"]
    if symbol not in target.read_text(encoding="utf-8"):
        return [f"{fid} {name}: symbol {symbol!r} does not occur in {path_part}"]
    return []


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
    names = catalog.mcp_groups.get(prefix, [])
    return "`" + prefix + "` (" + str(len(names)) + ")"


def _ui_cell(entry: str) -> str:
    """Render one ``ui`` entry: a route template or a ``file#Symbol`` surface."""
    if entry.startswith("/"):
        return "`" + entry + "`"
    path_part, _, symbol = entry.partition("#")
    return "`" + symbol + "` (`" + path_part + "`)"


def _check_cell(check: str) -> str:
    """Render one verification pointer, marking the non-test ones.

    Only ``*.py`` pointers are test files; the rest are documentation or
    configuration artefacts a row leans on, and the ``pytest`` recipe in §1 does
    not apply to them.
    """
    rendered = "`" + check + "`"
    return rendered if check.endswith(".py") else rendered + " (no test)"


def _has_method(catalog: Catalog, view: str, method: str) -> bool:
    """True when *view* or a base class it inherits from defines *method*."""
    return any(
        method in catalog.class_sources[name].methods
        for name in _lineage(catalog.class_sources, view)
        if name in catalog.class_sources
    )


def _crud_cell(catalog: Catalog, view: str) -> str:
    """Render which collection methods a ViewSet actually offers.

    A router registration alone does not promise CRUD: ``TraceabilityViewSet`` is
    a ``GenericViewSet`` with four actions and no ``list``/``retrieve``, and a
    plain "Collection" row would have implied a listing endpoint that 404s.
    """
    available = [
        method for method in ("list", "retrieve") if _has_method(catalog, view, method)
    ]
    return "`" + "`, `".join(available) + "`" if available else "*actions only*"



def render(catalog: Catalog) -> str:
    """Render the complete catalog page. Deterministic; no timestamps."""
    out: list[str] = []
    add = out.append
    routes = catalog.frontend_routes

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
    add("| A REST path (§3, §4, §5) | §5.1 router collections, §5.2 explicit `path()` "
        "routes, §5.3 routes of an included URLconf, §5.4 `@action` routes. A path "
        "that is in none of them is declared by neither the URLconf nor a ViewSet; "
        "the runtime authority next to it is the OpenAPI document (`/api/v1/schema/`) |")
    add("| An MCP tool (§3, §6) | §6 lists every tool in "
        "`docs/agent-templates/tool-manifest.json`; confirm a single tool with "
        "`grep '\"name\": \"<prefix>.<tool>\"' docs/agent-templates/tool-manifest.json` |")
    add("| A UI route (§2, §4) | "
        "`frontend/src/components/NavigationShell/NavigationShell.tsx`; §2 splits the "
        "table into page routes, deep-link templates and excluded entries, and a §4 "
        "reference is the **raw** `<Route path=...>` template |")
    add("| That a function works | run the `*.py` pointer from the \"Verified by\" "
        "column: `python3 -m pytest <file>.py -q` |")
    add("")
    add("Checklist for a new function or artifact type:")
    add("")
    add("1. Locate it in §3 (entity) or §4 (function). **A missing row is a bug in this")
    add("   page, not proof the feature does not exist** — regenerate and see §8.")
    add("2. Confirm its REST path appears verbatim in §5 — as a collection, a `path()`")
    add("   route, an included-URLconf route or a `@action` route.")
    add("3. Confirm its MCP tools appear in §6, or that the cell says `—`. `—` means")
    add("   \"this row has no MCP capability\"; it never means \"not enumerated\" — a")
    add("   surface that exists but is missing from the page is a bug in the page.")
    add("4. Run the referenced `*.py` pointer; a green run plus steps 2–3 is the")
    add("   evidence. Pointers that are not `*.py` are documentation or configuration")
    add("   and cannot run — they carry \"(no test)\".")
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
    add("| REST `path()` routes (§5.2) | "
        + str(len([entry for entry in catalog.rest_entries if entry.kind == "path"]))
        + " | `rest_api/urls.py` |")
    add("| REST routes from included URLconfs (§5.3) | "
        + str(len([entry for entry in catalog.rest_entries if entry.kind == "included"]))
        + " | `rest_api/urls.py` + the included URLconf |")
    add("| ViewSet `@action` decorator sites | "
        + str(catalog.action_decorator_sites)
        + " | `@action(...)` in `backend/rest_api/**` |")
    add("| Materialised `@action` routes (§5.4) | "
        + str(len(catalog.action_routes)) + " | decorators × router prefix |")
    add("| ... of those declared in a base class | "
        + str(len(catalog.inherited_action_routes)) + " | inheritance closure |")
    add("| ViewSets with action routes | " + str(len(catalog.action_viewsets))
        + " | decorators × router prefix |")
    add("| MCP tool groups (prefixes) | " + str(len(catalog.mcp_groups))
        + " | `tool-manifest.json` |")
    add("| MCP tools | " + str(catalog.tool_count) + " | `tool-manifest.json` |")
    add("| UI page routes | " + str(len(routes.pages)) + " | `NavigationShell.tsx` |")
    add("| UI deep-link templates (with `:param`) | " + str(len(routes.templates))
        + " | `NavigationShell.tsx` |")
    add("| UI entries excluded from the page count | " + str(len(routes.excluded))
        + " | `NavigationShell.tsx` |")
    add("")
    add("A `@action` site is one decorator; one site can become several routes, because")
    add("every ViewSet that inherits it serves its own copy. Both figures are reported")
    add("for exactly that reason — " + str(catalog.action_decorator_sites)
        + " sites do not mean " + str(catalog.action_decorator_sites) + " routes.")
    add("")

    # -- §2.1 the three UI buckets ----------------------------------------
    add("### 2.1 The shell's route buckets")
    add("")
    add("The shell file holds more `<Route>` entries than it has pages, so the buckets")
    add("are listed separately. Only the first two are addressable pages; a §4")
    add("reference always names the raw template of this table.")
    add("")
    add("**Pages** (" + str(len(routes.pages)) + "): "
        + (", ".join("`" + route + "`" for route in routes.pages) or "—"))
    add("")
    add("**Deep-link templates** (" + str(len(routes.templates)) + "): "
        + (", ".join("`" + route + "`" for route in routes.templates) or "—"))
    add("")
    add("**Excluded entries** (" + str(len(routes.excluded)) + "):")
    add("")
    add("| Entry | Why it is not a page |")
    add("|-------|----------------------|")
    for route, reason in routes.excluded:
        add("| `" + route + "` | " + reason + " |")
    add("")

    # -- §2.2 conditional navigation --------------------------------------
    add("### 2.2 Navigation entries that are not always visible")
    add("")
    add("Derived from `NAV_ITEMS` × `PRESET_VISIBILITY`")
    add("(`frontend/src/types/workspace.ts`). An entry that is absent here is visible")
    add("in every preset and carries no role gate.")
    add("")
    add("| Route | Visible in the presets | Role gate | Workspace flag |")
    add("|-------|------------------------|-----------|----------------|")
    for gate in catalog.nav_gates:
        visible = ", ".join("`" + preset + "`" for preset in gate.presets) or "*none*"
        add(
            "| `" + gate.route + "` | " + visible + " | "
            + ("`" + gate.requires + "`" if gate.requires else "—") + " | "
            + ("`" + gate.extra + "`" if gate.extra else "—") + " |"
        )
    add("")

    # -- §3 artifact/entity table -----------------------------------------
    add("## 3. Artifact & entity types")
    add("")
    add("One row per workflow-tracked or artifact-backed entity, plus the")
    add("cross-cutting stores that own neither a workflow preset nor a backing row")
    add("(memory entries, quality verdicts, prompt slots, preference values, attribute")
    add("definitions). `Soft-delete` is derived: a type can be outdated only if it")
    add("owns a backing `Artifact` row, because the outdate escape hatch sets a flag")
    add("on that row (`workflow.services.outdate`).")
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
    add("`GlossaryTerm` footnote: its `artifact` column is nullable and")
    add("`workflow.services._set_lifecycle_status` is a silent no-op when it is NULL.")
    add("A glossary term without a backing artifact therefore keeps a state that no")
    add("soft-delete can move; \"Soft-delete = yes\" holds for the terms that were")
    add("created with one.")
    add("")

    # -- §4 function areas ------------------------------------------------
    add("## 4. Function areas")
    add("")
    add("Grouped by domain. `REST` lists only paths this module can resolve in §5 —")
    add("URLconf entries and `@action` routes alike. `—` means the row has **no REST")
    add("capability** (MCP-only, UI-only or service-internal); it does not mean \"not")
    add("enumerated\". `Verified by` names the files that back the row and marks the")
    add("non-`*.py` ones with \"(no test)\".")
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
                + _cell(_ui_cell(route) for route in row.ui) + " | "
                + _cell(_check_cell(check) for check in row.checks) + " |"
            )
        add("")

    # -- §5 REST route inventory ------------------------------------------
    add("## 5. Complete REST route inventory")
    add("")
    add("Four derived sources: the router registrations (§5.1), the explicit `path()`")
    add("routes (§5.2), the patterns of URLconfs included into the REST namespace")
    add("(§5.3) and the `@action` decorators of the ViewSets (§5.4). Every route below")
    add("is mounted under `" + catalog.api_prefix + "/`.")
    add("")
    add("### 5.1 Router collections")
    add("")
    add("The `list`/`retrieve` column is read off the view classes: a registered")
    add("collection does not automatically offer a listing endpoint.")
    add("")
    add("| Collection | ViewSet | Kind | `list` / `retrieve` |")
    add("|------------|---------|------|---------------------|")
    router_rows = [
        entry for entry in catalog.rest_entries if entry.kind in {"router", "alias"}
    ]
    for entry in sorted(router_rows, key=lambda item: (item.kind != "router", item.path)):
        add(
            "| `" + entry.display + "` | `" + entry.view + "` | "
            + ("collection" if entry.kind == "router" else "legacy alias")
            + " | " + _crud_cell(catalog, entry.view) + " |"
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
    add("### 5.3 Included URLconfs")
    add("")
    add("`include()` mounts a second URLconf below the same prefix; its patterns are")
    add("routes of their own and would otherwise be invisible. The router mount")
    add("`path(\"\", include(router.urls))` is not listed here — its routes are §5.1.")
    add("")
    if not catalog.included_confs:
        add("_No `include()` of a separate URLconf._")
        add("")
    for conf in catalog.included_confs:
        add("- `" + conf.mount + "` → `" + conf.source + "`:")
        for route in conf.routes:
            add("  - `" + route + "`")
        add("")
    add("### 5.4 ViewSet `@action` routes")
    add("")
    add("Derived from the decorators: `detail=True` inserts `{pk}/`, the `url_path`")
    add("becomes the final segment, and a ViewSet that inherits an action serves its")
    add("own copy. `Declared in` names the class that carries the decorator, so an")
    add("inherited route is recognisable. A route marked *(regex)* keeps a regular")
    add("expression in its path.")
    add("")
    add("| Route | ViewSet | HTTP | Declared in |")
    add("|-------|---------|------|-------------|")
    for route in catalog.action_routes:
        add(
            "| `" + route.path + "`" + (" *(regex)*" if route.regex else "") + " | `"
            + route.view + "` | `" + route.methods + "` | `" + route.owner + "` |"
        )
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
    add("part of the `/api/v1/` REST surface. A `re_path` row is a regular-expression")
    add("route: `re_path ^api/v1/` is the JSON 404 for unclaimed API paths, which is")
    add("why it has to stay last in the URLconf.")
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
    add("1. **`@action` routes are enumerated statically, with limits.** §5.4")
    add("   materialises " + str(len(catalog.action_routes)) + " routes from "
        + str(catalog.action_decorator_sites) + " decorator sites, "
        + str(len(catalog.inherited_action_routes))
        + " of them declared in a base class. Inheritance is resolved over the")
    add("   classes of `backend/rest_api` only; an action inherited from a class")
    add("   outside that package would be missed. A `url_path` that itself contains a")
    add("   regex keeps its raw pattern. The authoritative runtime list stays the")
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
    add("6. **The route buckets are not the whole UI.** `/login` is a public route in")
    add("   the same shell file (excluded from the page count), `/*` is the")
    add("   authenticated wrapper around the route table, and a component the shell")
    add("   renders without a URL of its own (the global search overlay) is named in")
    add("   §4 as `Symbol` (`file`) instead of as a route.")
    add("7. **A test pointer is not a test result.** §4 names the file that covers a")
    add("   row; it does not claim the suite is green right now. A pointer that is not")
    add("   `*.py` cannot run at all and is marked \"(no test)\".")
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
    # The mode is named explicitly instead of being inferred from "not --write":
    # a typo'd flag would otherwise silently fall back to the verify path, and a
    # CI step that meant to check would look like it had (or had not) written.
    write_mode = args.write
    check_mode = args.check or not args.write
    assert write_mode != check_mode, "exactly one mode must be selected"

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

    if check_mode:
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

    refusal = _write_refusal(target)
    if refusal is not None:
        print(f"error: {refusal}", file=sys.stderr)
        return 1

    if current == rendered:
        print(f"{CATALOG_REL.as_posix()} is already current.")
        return 0
    target.write_text(rendered, encoding="utf-8")
    print(f"Rewrote {CATALOG_REL.as_posix()} from the registries.")
    return 0


def _write_refusal(target: Path) -> str | None:
    """Return why *target* must not be written, or ``None`` when it may be.

    The page is a generated file inside ``docs/``. A symlink there (or a
    ``CATALOG_REL`` pointing anywhere else) would let the generator write through
    it — into the repository or beyond — on every ``--write``, so the resolved
    destination is checked instead of the declared one.
    """
    docs_root = (REPO_ROOT / "docs").resolve()
    if target.is_symlink():
        return f"{CATALOG_REL.as_posix()} is a symlink; refusing to write through it"
    resolved = target.resolve()
    if not resolved.is_relative_to(docs_root):
        return f"{resolved} is outside {docs_root}; refusing to write there"
    return None


if __name__ == "__main__":
    raise SystemExit(main())
