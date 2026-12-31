"""DOC-008 drift guard: the numbers written in the docs must match the code.

``scripts/generate_doc_counts.py`` is the single source of truth. This test
parses the numbers *actually written* in CODEBASE_OVERVIEW.md, project.yaml,
AGENTS.md and CLAUDE.md and compares them to the freshly measured values. It
checks the docs instead of rewriting them, so CI can never silently "fix" a
drifted claim.

Since #2130 it does not only look at hand-picked lines:
``test_every_count_claim_matches_ssot`` and ``test_count_claim_inventory`` scan
project.yaml and CLAUDE.md *whole* for every figure the SSOT measures, so a claim
cannot escape the guard by moving to another block, and a new claim has to be
recorded with its own inventory entry before it is accepted.

Before the S6.1-C fix every assertion here failed: the docs claimed 16 L2
systems, 16+5 / 16+2 ViewSets, 1041 / 396 / 71 test files and 68 services /
70 E2E specs.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

# scripts/tests/<file>.py -> parents[2] is the repository root.
REPO_ROOT = Path(__file__).resolve().parents[2]
_GENERATOR_PATH = REPO_ROOT / "scripts" / "generate_doc_counts.py"
_SPEC = importlib.util.spec_from_file_location("doc_counts", _GENERATOR_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_doc_counts = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_doc_counts)
COUNTS = _doc_counts.generate_counts()

OVERVIEW = REPO_ROOT / "docs" / "CODEBASE_OVERVIEW.md"
PROJECT_YAML = REPO_ROOT / ".meta-config" / "project.yaml"
AGENTS = REPO_ROOT / "AGENTS.md"
CLAUDE = REPO_ROOT / "CLAUDE.md"


def _line(path: Path, *needles: str) -> str:
    """Return the unique line containing all ``needles`` (robust to line shifts)."""
    matches = [
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if all(needle in line for needle in needles)
    ]
    assert len(matches) == 1, (
        f"expected exactly one line with {needles!r} in {path.name}, "
        f"found {len(matches)}"
    )
    return matches[0]


def _ints(line: str, pattern: str) -> tuple[int, ...]:
    """Extract all captured integers from ``line`` using ``pattern``."""
    match = re.search(pattern, line)
    assert match is not None, f"pattern {pattern!r} did not match: {line!r}"
    return tuple(int(group) for group in match.groups())


def test_overview_django_apps() -> None:
    assert _ints(_line(OVERVIEW, "`REQFLOW_APPS`) auf dem Backend"), r"mit (\d+) Django-Apps") == (
        COUNTS["django_apps"],
    )


def test_overview_viewset_header() -> None:
    line = _line(OVERVIEW, "**Exportierte API (", "ViewSets")
    assert _ints(
        line, r"Exportierte API \((\d+) ViewSets / (\d+) Router-Registrierungen\)"
    ) == (COUNTS["viewset_classes"], COUNTS["viewset_registrations"])


def test_overview_viewset_component_list() -> None:
    line = _line(OVERVIEW, "- `views.py` — ")
    assert _ints(
        line, r"- `views\.py` — (\d+) ViewSets / (\d+) Router-Registrierungen"
    ) == (COUNTS["viewset_classes"], COUNTS["viewset_registrations"])


def test_project_yaml_version_summary_counts() -> None:
    # Anchored on the summary sentence itself, not on a figure: the volatile
    # test-file counts were deliberately removed from this line, so the old
    # "Backend-Testdateien" anchor no longer exists. Anchoring on a claim was
    # the #2130 failure mode anyway -- deleting the claim broke the anchor.
    line = _line(PROJECT_YAML, "Stand VERSION ", "E2E-Spec-Dateien")
    assert _ints(line, r"(\d+) E2E-Spec-Dateien") == (COUNTS["e2e_specs"],)
    assert _ints(line, r"MCP-Katalog (\d+) Tools") == (COUNTS["mcp_tools"],)


# --- Every count claim in project.yaml, not just the `variables` block ------
#
# #2130: the test above reads exactly one line -- the `variables` "Stand VERSION"
# summary at the bottom of the file -- while the same figures are written five
# more times in `PROJECT_STRUCTURE` with different values. Those five were
# unguarded, so they drifted to "97 *_service.py" and "75 Spec-Dateien"; commit
# 1431c1cd then bumped the guarded line (86 -> 94 specs) and left the structure
# block stale, with a green guard.
#
# The two tests below close that by construction instead of by adding five more
# `_line` calls: they scan the whole file for every figure the SSOT measures, so
# a claim cannot escape the guard by moving to a different block, and a NEW
# claim cannot be introduced without being reviewed.
#
# Scope, stated honestly: these patterns cover the figures
# `generate_doc_counts.py` measures. The file also carries deployment-topology
# numbers (9 default services, 5 minimal services) and the MCP group count (50),
# which the SSOT does not measure -- guarding those would mean inventing a
# measurement for them, which is a different change.

# metric key -> the shape a claim of that figure takes in a doc file.
# DOCS-SE-15 / audit 2026-12-04: the number of test *files* changes with every
# added test, so a hard equality gate makes merges order-dependent (two PRs each
# add one file; whichever merges second fails although it is correct). The claim
# is still inventoried below, but its *value* is not enforced. The stable counts
# (apps, services, viewsets, tools, e2e specs) stay enforced.
VOLATILE_COUNT_METRICS: frozenset[str] = frozenset(
    {"backend_test_files", "frontend_test_files"}
)

_COUNT_CLAIM_PATTERNS: tuple[tuple[str, str], ...] = (
    ("backend_test_files", r"(?P<n>\d+) Backend-Testdateien"),
    ("e2e_specs", r"(?P<n>\d+) (?:E2E-)?Spec-Dateien"),
    ("frontend_test_files", r"(?P<n>\d+) Frontend-Testdateien"),
    ("django_apps", r"(?P<n>\d+) Django-Apps"),
    ("mcp_tools", r"(?P<n>\d+) Tools"),
    ("service_files", r"(?P<n>\d+) \*_service\.py"),
    ("viewset_classes", r"(?P<n>\d+) ViewSets"),
    ("viewset_registrations", r"(?P<n>\d+) Router-Registrierungen"),
)

# How many claims of each figure each scanned file carries today -- the
# completeness half. A NEW occurrence is a place nobody is thinking about yet, so
# it has to be reviewed and recorded here. Fixing the number alone is not enough:
# that is precisely how the five stale places survived for months.
#
# CLAUDE.md is scanned too because it is the same defect one level up: it repeats
# the structure block by hand (outside the agent-meta managed markers, so no sync
# regenerates it) and carried "101 *_service.py" / "75 Spec-Dateien" while
# AGENTS.md next to it was already correct. A guard that covers one of two
# sibling files is how that happens.
#
# CODEBASE_OVERVIEW.md is deliberately NOT in this table. It numbers the MCP
# tools per group ("11 Tools" in the suggestion group, and so on), so the generic
# `N Tools` pattern matches a dozen legitimate per-group counts there; that file
# keeps its precise `_line`-anchored tests above instead.
_CLAIM_INVENTORIES: dict[Path, dict[str, int]] = {
    PROJECT_YAML: {
        # No test-file claim left: both figures are volatile (see
        # VOLATILE_COUNT_METRICS) and were removed from the "Stand VERSION"
        # summary on purpose -- the SSOT command is quoted instead of a number,
        # so a zero here is the intended state, not a gap.
        "backend_test_files": 0,
        "django_apps": 0,  # only CODEBASE_OVERVIEW / AGENTS.md carry this one
        "e2e_specs": 3,  # PROJECT_STRUCTURE x2, variables x1
        "frontend_test_files": 0,
        "mcp_tools": 4,  # description, PROJECT_STRUCTURE x2, patterns x1
        "service_files": 3,  # PROJECT_STRUCTURE x2, patterns/ ADR-01 x1
        "viewset_classes": 2,  # description, patterns
        "viewset_registrations": 2,  # description, patterns
    },
    CLAUDE: {
        "backend_test_files": 0,
        "django_apps": 0,
        "e2e_specs": 1,  # PROJECT_STRUCTURE block
        "frontend_test_files": 0,
        "mcp_tools": 2,  # description, patterns
        "service_files": 2,  # PROJECT_STRUCTURE block, patterns/ ADR-01
        "viewset_classes": 1,  # patterns
        "viewset_registrations": 1,  # patterns
    },
}


def _count_claims(path: Path) -> list[tuple[int, str, int, str]]:
    """Every guarded count claim in ``path``, as (line_no, metric, value, text)."""
    claims: list[tuple[int, str, int, str]] = []
    for line_no, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        for metric, pattern in _COUNT_CLAIM_PATTERNS:
            for match in re.finditer(pattern, line):
                claims.append((line_no, metric, int(match.group("n")), line.strip()))
    return claims


def test_every_count_claim_matches_ssot() -> None:
    """No figure anywhere in a scanned doc may disagree with the SSOT."""
    mismatches = [
        f"  {path.name} line {line_no}: {metric} = {value}, "
        f"SSOT says {COUNTS[metric]} -- {text}"
        for path in _CLAIM_INVENTORIES
        for line_no, metric, value, text in _count_claims(path)
        if metric not in VOLATILE_COUNT_METRICS and value != COUNTS[metric]
    ]
    assert not mismatches, (
        f"DOCS-DRIFT: {len(mismatches)} count claim(s) disagree with "
        "scripts/generate_doc_counts.py; update the docs from the SSOT "
        "(python3 scripts/generate_doc_counts.py --commands):\n"
        + "\n".join(mismatches)
    )


def test_count_claim_inventory() -> None:
    """A new claim of a guarded figure has to be reviewed, not just written."""
    for path, inventory in _CLAIM_INVENTORIES.items():
        found: dict[str, int] = dict.fromkeys(
            (metric for metric, _ in _COUNT_CLAIM_PATTERNS), 0
        )
        for _, metric, _, _ in _count_claims(path):
            found[metric] += 1
        assert found == inventory, (
            f"the set of guarded count claims in {path.name} changed: "
            f"{found!r} != {inventory!r}. A new occurrence of a figure is a place "
            "that can drift unobserved (that is exactly what #2130 was) -- check "
            "it against the SSOT and record it in _CLAIM_INVENTORIES."
        )


def test_agents_service_file_counts() -> None:
    expected = (COUNTS["service_files"],)
    assert _ints(
        _line(AGENTS, "Layer 2: application ("),
        r"application \((\d+) \*_service\.py\)",
    ) == expected
    assert _ints(
        _line(AGENTS, "Domain-Fassade ("),
        r"Domain-Fassade \((\d+) \*_service\.py\)",
    ) == expected


def test_agents_e2e_spec_count() -> None:
    assert _ints(
        _line(AGENTS, "Playwright/Chromium E2E-Tests"),
        r"E2E-Tests \((\d+) Spec-Dateien",
    ) == (COUNTS["e2e_specs"],)


def test_agent_templates_readme_quotes_the_live_manifest() -> None:
    """#2577 (audit): the shipped template README named 314 tools/50 prefixes.

    The figure sits outside the guarded claim inventory, so it drifted three
    betas behind the manifest every generator reads from.
    """
    import json

    repo_root = Path(__file__).resolve().parents[2]
    manifest = json.loads(
        (repo_root / "docs" / "agent-templates" / "tool-manifest.json").read_text(
            encoding="utf-8"
        )
    )
    tools = manifest["tools"]
    prefixes = len({tool["name"].split(".", 1)[0] for tool in tools})
    text = (repo_root / "docs" / "agent-templates" / "README.md").read_text(
        encoding="utf-8"
    )
    assert f"{manifest['tool_count']} tools, {prefixes} prefixes" in text, (
        "docs/agent-templates/README.md must quote the live manifest counts "
        f"({manifest['tool_count']} tools, {prefixes} prefixes)"
    )


def test_project_yaml_stand_version_matches_version_file() -> None:
    """#2577 (audit): the "Stand VERSION" prose in project.yaml drifted.

    At beta.15 it still said beta.12, and nothing checked it. The file is the
    release process's own summary, so it must follow VERSION exactly.
    """
    repo_root = Path(__file__).resolve().parents[2]
    version = (repo_root / "VERSION").read_text(encoding="utf-8").strip()
    text = (repo_root / ".meta-config" / "project.yaml").read_text(encoding="utf-8")
    claims = [
        claim.rstrip(".")
        for claim in re.findall(r"Stand VERSION ([0-9][0-9A-Za-z.\-]*)", text)
    ]
    assert claims, "project.yaml no longer declares a 'Stand VERSION'"
    stale = [claim for claim in claims if claim != version]
    assert not stale, (
        f"DOCS-DRIFT: project.yaml says Stand VERSION {stale}, VERSION is "
        f"{version}; update .meta-config/project.yaml (then "
        "python3 .agent-meta/scripts/sync.py)"
    )
