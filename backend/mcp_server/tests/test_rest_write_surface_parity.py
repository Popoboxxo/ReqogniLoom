"""The REST-write side of the #2214 policy: every mutating operation is classified.

Why this module exists
----------------------
The tool-side ratchet (``test_entity_surface_parity.py``) asks "does every MCP
tool have a REST twin?". This one asks the mirror question, and it is the half
that actually hurts when it is missing: **does every REST write capability have
an agent-reachable MCP tool?** A write route that exists but is unreachable over
MCP is invisible to every agent -- the same class of defect as #1080, one
direction further out -- and until #2214 nobody could enumerate it, because
there was no tool -> route map to compare against.

The measured set is *not* a hand-written list. It is the ``post``/``put``/
``patch``/``delete`` subset of
``rest_api/tests/fixtures/openapi_operations_manifest.json``, a committed
inventory that is itself drift-gated against the live drf-spectacular schema in
both directions (``test_schema_completeness_1388.py``). A route added without
regenerating that file fails there, so this ratchet cannot silently miss it.

Three buckets, one per operation
--------------------------------
1. **MAPPED** — an MCP tool in ``TOOL_REST_TWINS`` names this operation, that
   tool is in the live registry, and it is classified ``is_write`` there. A
   write route whose only named twin is read-classified is *not* a write twin:
   it is a read-only capability published under a write verb, and it lands in
   the OPEN bucket instead (see the baseline's ``_comment``).
2. **REST_ONLY_BY_DESIGN** — genuinely agent-hostile surfaces: credential and
   identity paths, human-facing feeds, inbound provider webhooks, the
   workspace-level workflow editor, operator configuration. Reason + issue are
   mandatory.
3. **OPEN** — measured, no twin recorded yet, held in
   ``rest_write_surface_baseline.json`` with an ``#NNN`` marker. This is a
   measurement, not a decision: the list only shrinks.

Re-baseline with ``$REST_WRITE_SURFACE_REBASELINE`` (see
``mcp_server/tests/ratchet_framework.py``, the one table of entry points). A
normal run resolves no target and writes nothing.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from mcp_server.management.commands.export_tool_manifest import build_manifest
from mcp_server.tests.entity_surface_matrix import (
    REST_WRITE_ONLY_BY_DESIGN,
    TOOL_REST_TWINS,
    load_operations_manifest,
    load_write_operations,
    rest_write_only_operations,
)
from mcp_server.tests.ratchet_framework import (
    GAP_MIN_REASON_LENGTH,
    ISSUE_PATTERN,
    assert_no_stale_entries,
    assert_no_undocumented_gaps,
    entry_point,
    gap_keys,
    maybe_rebaseline,
    split_baseline,
)

BASELINE_PATH = Path(__file__).with_name("rest_write_surface_baseline.json")

#: This ratchet's row in the shared re-baseline table (#2214).
RATCHET = entry_point("rest-write-surface")

#: Below this the inventory cannot plausibly be the real API surface, so a
#: truncated or hand-emptied file is treated as "not read" rather than "green".
MIN_EXPECTED_WRITE_OPERATIONS = 300

pytestmark = pytest.mark.django_db


def _live_tools() -> dict[str, dict[str, Any]]:
    """Every tool the live registry advertises, indexed by name.

    Same walk as ``tools/list`` (``build_manifest``) -- no DB, no API key, and
    therefore no staleness window.
    """
    return {tool["name"]: tool for tool in build_manifest()["tools"]}


def _mapped_write_operations(live: dict[str, dict[str, Any]]) -> set[tuple[str, str]]:
    """Operations whose twin tool exists live *and* is classified ``is_write``."""
    return {
        (method, path)
        for tool, operations in TOOL_REST_TWINS.items()
        if live.get(tool, {}).get("is_write")
        for method, path in operations
    }


def _baseline_document() -> dict[str, Any]:
    """The committed baseline, or a fresh document when it is absent."""
    if BASELINE_PATH.is_file():
        return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    return {
        "_comment": [
            "OPEN bucket of the REST write-surface parity ratchet (#2214).",
            f"Regenerate with: {RATCHET.command}",
        ],
        "violations": [],
    }


def _open_keys() -> set[str]:
    if not BASELINE_PATH.is_file():
        pytest.fail(
            f"{BASELINE_PATH.name} is missing. It records the write operations "
            "that have no MCP twin *recorded yet*; without it a new route cannot "
            "be told apart from an accepted open one. Create it as "
            '{"violations": [], "generated_from": "..."}.'
        )
    document = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    return gap_keys(document.get("violations", []), source=BASELINE_PATH.name)


#: The issue marker every OPEN entry carries. It is part of the KEY, not
#: decoration: the framework's legacy plain-string form validates the entry
#: *itself* (reason and issue in one string), so the measured key and the
#: baseline entry have to be the same string.
OPEN_ISSUE = "#2214"


def _key(operation: tuple[str, str]) -> str:
    method, path = operation
    return f"{method} {path} {OPEN_ISSUE}"


# ---------------------------------------------------------------------------
# The measurement is real
# ---------------------------------------------------------------------------


def test_the_operations_inventory_was_actually_read() -> None:
    """A missing, empty or truncated inventory must fail, never pass vacuously."""
    all_operations = load_operations_manifest()
    writes = load_write_operations()
    assert len(writes) >= MIN_EXPECTED_WRITE_OPERATIONS, (
        f"only {len(writes)} write operations measured (expected at least "
        f"{MIN_EXPECTED_WRITE_OPERATIONS}) — the inventory is truncated, or "
        "the METHOD normalization broke. A ratchet that measures an empty set "
        "is green for the wrong reason."
    )
    assert writes <= all_operations
    for method, path in writes:
        assert method in ("POST", "PUT", "PATCH", "DELETE"), (method, path)
        assert path.startswith("/api/v1/"), (method, path)


# ---------------------------------------------------------------------------
# Three-valued classification
# ---------------------------------------------------------------------------


def test_every_write_operation_is_in_exactly_one_bucket() -> None:
    """MAPPED / REST_ONLY_BY_DESIGN / OPEN — disjoint, and together complete."""
    live = _live_tools()
    writes = load_write_operations()
    mapped = _mapped_write_operations(live) & writes
    rest_only = rest_write_only_operations() & writes
    open_bucket = _open_keys()

    problems: list[str] = []
    overlap = mapped & rest_only
    for method, path in sorted(overlap):
        problems.append(
            f"{method} {path}: MAPPED and REST_ONLY_BY_DESIGN at the same time"
        )
    classified = {_key(op) for op in mapped | rest_only}
    for key in sorted(open_bucket & classified):
        problems.append(f"{key}: in the OPEN baseline AND already classified")

    unclassified = sorted(writes - mapped - rest_only)
    for operation in unclassified:
        method, path = operation
        if _key(operation) in open_bucket:
            continue
        key = f"{method} {path}"
        problems.append(
            f"{key}: not classified. Pick one of the three:\n"
            "      MAPPED               — name the MCP tool that performs it in "
            "entity_surface_matrix.TOOL_REST_TWINS (the tool must be live and "
            "classified is_write);\n"
            "      REST_ONLY_BY_DESIGN  — add it to REST_WRITE_ONLY_BY_DESIGN "
            "with a reason and an issue, if an MCP twin would be agent-hostile "
            "or unusable;\n"
            "      OPEN                 — record it in "
            "rest_write_surface_baseline.json as work still to do."
        )

    for key in sorted(open_bucket - {_key(op) for op in writes}):
        problems.append(
            f"{key}: in the OPEN baseline but no longer a published write "
            "operation — delete the stale entry"
        )

    assert not problems, (
        "REST write-surface classification is inconsistent:\n  "
        + "\n  ".join(problems)
    )


def test_a_read_classified_tool_never_claims_a_write_operation_silently() -> None:
    """A read tool may only point at a write-verb route that is *recorded*.

    ``audit.ai_review`` is the case worth naming: REST publishes it as
    ``POST .../audit/ai-review/`` but the capability persists nothing, so the
    MCP twin is deliberately READ. Such a pair must not silently count as write
    parity (the bucket test already refuses that), and it must be *recorded* --
    otherwise the route disappears into the MAPPED set on the tool side and into
    nowhere on the write side.

    Two recordings satisfy that, and both are explicit:
    :data:`REST_WRITE_ONLY_BY_DESIGN` (the #2214 wave-3 decision: read
    semantics behind a write verb, so no WRITE tool will ever map it) or the
    OPEN baseline (measured, not yet classified). The invariant this test
    protects is "recorded, not silent" — a write-verb route a READ tool reaches
    in neither bucket is the defect.
    """
    live = _live_tools()
    open_bucket = _open_keys()
    rest_only = rest_write_only_operations()
    writes = load_write_operations()
    mapped_by_write_tools = _mapped_write_operations(live)
    problems: list[str] = []
    for tool, operations in sorted(TOOL_REST_TWINS.items()):
        if tool not in live:
            problems.append(f"{tool}: mapped but not in the live registry")
            continue
        if live[tool]["is_write"]:
            continue
        for operation in operations:
            # A write operation already reached by a *write*-classified twin is
            # MAPPED; naming it from a read tool too (a preview that happens to
            # share the route) is not an inconsistency.
            if operation not in writes or operation in mapped_by_write_tools:
                continue
            if operation in rest_only or _key(operation) in open_bucket:
                continue
            problems.append(
                f"{tool} is read-classified but maps the write operation "
                f"{operation[0]} {operation[1]}, which is recorded in neither "
                "bucket. Either the tool's classification is wrong (a read "
                "tier must not reach a mutation) or it is a read capability "
                "published under a write verb -- record it in "
                "REST_WRITE_ONLY_BY_DESIGN with that reason, or as "
                f'"{_key(operation)}" in rest_write_surface_baseline.json.'
            )
    assert not problems, "\n  ".join(problems)


def test_rest_only_entries_are_real_and_justified() -> None:
    """Every REST-only decision names a published operation, a reason, an issue."""
    writes = load_write_operations()
    problems: list[str] = []
    for exclusion in REST_WRITE_ONLY_BY_DESIGN:
        operation = (exclusion.method, exclusion.path)
        if operation not in writes:
            problems.append(
                f"{exclusion.key}: not a published write operation any more — "
                "remove the stale REST-only entry"
            )
        if len(exclusion.reason.strip()) < GAP_MIN_REASON_LENGTH:
            problems.append(
                f"{exclusion.key}: reason must be at least "
                f"{GAP_MIN_REASON_LENGTH} characters, saying why THIS operation "
                "must not be agent-reachable"
            )
        if not ISSUE_PATTERN.search(exclusion.issue):
            problems.append(
                f"{exclusion.key}: issue must reference a tracker item (#NNN)"
            )
    assert not problems, "REST_WRITE_ONLY_BY_DESIGN is malformed:\n  " + "\n  ".join(
        problems
    )


def test_the_write_ratchet_is_strictly_shrinking() -> None:
    """The OPEN bucket only shrinks; a new entry is a regression."""
    live = _live_tools()
    writes = load_write_operations()
    open_measured = {
        _key(operation)
        for operation in writes
        - _mapped_write_operations(live)
        - rest_write_only_operations()
    }
    baselined = _open_keys()
    diff = split_baseline(open_measured, baselined)

    document = _baseline_document()
    maybe_rebaseline(
        RATCHET,
        measured=open_measured,
        previous=document,
        document=document,
        default_path=None,
    )
    assert_no_undocumented_gaps(diff, RATCHET)
    assert_no_stale_entries(diff, RATCHET)
