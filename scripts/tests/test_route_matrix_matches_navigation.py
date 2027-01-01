"""Guard: the UI route matrix covers every navigable route (#2670 F9).

``SidebarNavigation.tsx::NAV_ITEMS`` is the single source of truth for the
routes the product exposes in its navigation. ``e2e/helpers/a11y-sweep.ts::
CURATED_ROUTES`` is the UI route matrix that the five-theme a11y sweep executes.
Earlier drift left navigation entries such as ``/change-requests`` and
``/test-plans`` without a matrix cell. This guard derives both lists from the
files and fails for any navigation route missing from the matrix, or for a
matrix entry that no longer exists in the router.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SIDEBAR = REPO_ROOT / "frontend" / "src" / "components" / "NavigationShell" / "SidebarNavigation.tsx"
ROUTER = REPO_ROOT / "frontend" / "src" / "components" / "NavigationShell" / "NavigationShell.tsx"
MATRIX = REPO_ROOT / "e2e" / "helpers" / "a11y-sweep.ts"


def _nav_routes() -> set[str]:
    text = SIDEBAR.read_text(encoding="utf-8")
    block = re.search(r"const NAV_ITEMS: NavItem\[\] = \[(.*?)\n\];", text, re.S)
    assert block, "NAV_ITEMS block not found in SidebarNavigation.tsx"
    return set(re.findall(r'path:\s*"([^"]+)"', block.group(1)))


def _matrix_routes() -> set[str]:
    text = MATRIX.read_text(encoding="utf-8")
    block = re.search(
        r"export const CURATED_ROUTES: Array<\[string, string\]> = \[(.*?)\n\];",
        text,
        re.S,
    )
    assert block, "CURATED_ROUTES block not found in e2e/helpers/a11y-sweep.ts"
    return {route for _, route in re.findall(r"\['([^']+)',\s*'([^']+)'\]", block.group(1))}


def _router_static_routes() -> set[str]:
    text = ROUTER.read_text(encoding="utf-8")
    return set(re.findall(r'<Route\s+path="(/[^"*]*)"', text))


def test_every_navigation_route_is_in_the_ui_matrix() -> None:
    nav = _nav_routes()
    matrix = _matrix_routes()
    missing = sorted(nav - matrix)
    assert not missing, (
        "navigation routes missing from e2e/helpers/a11y-sweep.ts CURATED_ROUTES: "
        f"{missing}"
    )


def test_matrix_entries_are_registered_router_paths() -> None:
    matrix = _matrix_routes()
    router = _router_static_routes()
    known_non_router = {
        # The dynamic CR detail entry is a concrete probe for `/change-requests/:id`.
        "/change-requests/00000000-0000-0000-0000-000000000000",
    }
    unknown = sorted(
        route
        for route in matrix
        if route not in router and route not in known_non_router
    )
    assert not unknown, (
        "CURATED_ROUTES entries are not registered in NavigationShell.tsx: "
        f"{unknown}"
    )


def test_known_route_gap_is_closed() -> None:
    matrix = _matrix_routes()
    for route in (
        "/change-requests",
        "/test-plans",
        "/data-transfer",
        "/connections",
        "/suggestions",
        "/inbox",
    ):
        assert route in matrix, f"route matrix is missing {route}"
