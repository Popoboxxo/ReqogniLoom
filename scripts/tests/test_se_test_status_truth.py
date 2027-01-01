"""DOCS-SE-02 guard: no Implemented L1 requirement may claim it is untested.

The L1 requirement document is mirrored from repository evidence by
``scripts/generate_se_test_status.py``. This guard fails when the mirror drifts:

1. an ``Implementation State: Implemented`` L1 requirement carries
   ``Test Status: Missing`` although a backend test references it directly or
   through a decomposed child requirement (the exact DOCS-SE-02 finding), and
2. the generated artifacts are stale (``generate_se_test_status.py --check``).

It also pins the evidence for the ten requirements named in DOCS-SE-02 so a
deleted test cannot silently downgrade them again, and checks that the test
scanner is not vacuous.

Stdlib only; reads the repository as data (mirrors the other script guards).
CI wiring: add this file to the explicit pytest list in
``.github/workflows/ci.yml`` next to ``scripts/tests/test_se_frontmatter_coverage.py``.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
GENERATOR = REPO_ROOT / "scripts" / "generate_se_test_status.py"
L1_DOC = REPO_ROOT / "docs" / "se" / "L1" / "Gesamtsystem" / "L1_Gesamtsystem_Requirements.md"
COVERAGE_REPORT = REPO_ROOT / "docs" / "se" / "test_coverage_report.md"

#: DOCS-SE-02 named eleven implemented requirements whose tests existed. Ten are
#: backed by repository evidence; REQ-L1-030 has none in the checkout and stays
#: `Missing` on purpose (database `verifies` links are not part of the repo).
EVIDENCE_REQUIRED = (
    "REQ-L1-006",
    "REQ-L1-007",
    "REQ-L1-011",
    "REQ-L1-013",
    "REQ-L1-014",
    "REQ-L1-015",
    "REQ-L1-016",
    "REQ-L1-017",
    "REQ-L1-025",
    "REQ-L1-026",
)


def _load_generator() -> ModuleType:
    """Load the generator as a module (dataclasses need ``sys.modules``)."""
    spec = importlib.util.spec_from_file_location("generate_se_test_status", GENERATOR)
    assert spec is not None and spec.loader is not None, GENERATOR
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


MODULE = _load_generator()


def _evidence() -> tuple[dict[str, list[tuple[str, str | None]]], int]:
    references, test_count = MODULE.collect_test_references()
    # The decomposition closure comes from the SE docs; rebuild it once.
    children = MODULE.collect_children()
    return MODULE.build_evidence(references, children), test_count


def test_implemented_missing_requirement_with_backend_evidence() -> None:
    """An Implemented + Missing L1 requirement must not have test evidence."""
    text = L1_DOC.read_text(encoding="utf-8")
    evidence, _ = _evidence()
    offenders: list[str] = []
    for block in MODULE.parse_l1_blocks(text):
        if block.impl_state != "Implemented" or block.status != "Missing":
            continue
        refs = evidence.get(block.req_id, [])
        if refs:
            sample = ", ".join(f"{ref} (via {via})" if via else ref for ref, via in refs[:2])
            offenders.append(f"{block.req_id}: Test Status is Missing but {sample}")
    assert not offenders, (
        "DOCS-DRIFT: DOCS-SE-02 implemented requirements claim they are untested "
        "although backend tests reference them — regenerate: "
        "python3 scripts/generate_se_test_status.py\n" + "\n".join(offenders)
    )


def test_docs_se_02_evidence_is_still_present() -> None:
    """The ten repaired requirements still have repository test evidence."""
    evidence, _ = _evidence()
    missing = [req_id for req_id in EVIDENCE_REQUIRED if not evidence.get(req_id)]
    assert not missing, (
        "DOCS-SE-02 evidence disappeared for "
        f"{missing} — the referenced tests were deleted or renamed. Re-derive the "
        "markers and explain the regression instead of silently downgrading."
    )


def test_generated_artifacts_are_up_to_date() -> None:
    """``generate_se_test_status.py --check`` reports both artifacts as clean."""
    assert MODULE.main(["--check"]) == 0, (
        "DOCS-DRIFT: SE test-status artifacts are stale — regenerate: "
        "python3 scripts/generate_se_test_status.py"
    )


def test_reference_scan_is_not_vacuous() -> None:
    """The scanner still sees the backend test corpus and its REQ references."""
    references, test_count = MODULE.collect_test_references()
    assert test_count > 1000, f"only {test_count} backend tests scanned"
    assert len(references) > 100, (
        f"only {len(references)} requirements referenced by backend tests — "
        "the scanner or the test corpus shrank unexpectedly"
    )
    for req_id, refs in references.items():
        for ref, _strength in refs:
            path = ref.split("::", 1)[0]
            assert (REPO_ROOT / path).is_file(), f"{req_id}: dangling reference {ref}"


# ---------------------------------------------------------------------------
# #2321 — the generated-vs-hand-maintained merge is deterministic
# ---------------------------------------------------------------------------

#: Two evidence refs in two different files render as ``<ref>, (+1 more)``
#: because ``MAX_REPORT_REFS`` is 1.
_TWO_REFS = {
    "REQ-L2-BL-003": [
        ("backend/baseline/tests/test_a.py::test_added", None),
        ("backend/baseline/tests/test_b.py::test_other", None),
    ]
}


def _report_with(verification: str) -> str:
    """Minimal coverage report carrying one REQ-L2-BL-003 row."""
    return (
        "| REQ-ID | Test Status | Verification | Source |\n"
        "| --- | --- | --- | --- |\n"
        f"| REQ-L2-BL-003 | Covered | {verification} | src.md |\n"
    )


def _render(text: str, evidence: dict) -> str:
    return MODULE.render_coverage(text, evidence, {})


def test_render_coverage_is_idempotent() -> None:
    """Two consecutive runs over unchanged evidence produce identical text.

    The old merge appended the previous cell as a "hand-maintained suffix"
    whenever it was not a *prefix* of the new value, so a re-run could rewrite
    the same row differently.
    """
    once = _render(_report_with("—"), _TWO_REFS)
    twice = _render(once, _TWO_REFS)
    assert once == twice
    assert "backend/baseline/tests/test_a.py::test_added, (+1 more)" in once


def test_duplicated_test_reference_collapses_to_one() -> None:
    """The observed #2321 shape ``<ref>, (+1 more); <ref>`` names the ref once."""
    duplicated = (
        "backend/baseline/tests/test_a.py::test_added, (+1 more); "
        "backend/baseline/tests/test_a.py::test_added"
    )
    rendered = _render(_report_with(duplicated), _TWO_REFS)
    row = next(
        line for line in rendered.splitlines() if line.startswith("| REQ-L2-BL-003 |")
    )
    assert row.count("test_added") == 1, row
    assert "test_added, (+1 more)" in row


def test_stale_generated_fragment_is_dropped_when_evidence_shrinks() -> None:
    """A shrunken evidence set must not keep the old ``(+N more)`` annotation.

    That fragment is stale generator output, not hand-maintained text: it
    starts with the value the generator now produces.
    """
    shrunk = {
        "REQ-L2-BL-003": [("backend/baseline/tests/test_a.py::test_added", None)]
    }
    rendered = _render(
        _report_with("backend/baseline/tests/test_a.py::test_added, (+1 more)"), shrunk
    )
    row = next(
        line for line in rendered.splitlines() if line.startswith("| REQ-L2-BL-003 |")
    )
    assert "(+1 more)" not in row
    assert row.count("test_added") == 1


def test_hand_maintained_suffix_survives_and_never_doubles() -> None:
    """A suffix the generator does not produce survives, exactly once, on re-runs."""
    evidence = {
        "REQ-L2-BL-003": [("backend/baseline/tests/test_a.py::test_added", None)]
    }
    text = _report_with(
        "backend/baseline/tests/test_a.py::test_added; ACCEPTANCE-TEST-042"
    )
    once = _render(text, evidence)
    twice = _render(once, evidence)
    assert "ACCEPTANCE-TEST-042" in once
    assert once.count("ACCEPTANCE-TEST-042") == 1
    assert once == twice


def test_real_coverage_report_names_the_reference_once() -> None:
    """Regression pin for the committed artifact: the #2321 cell is repaired.

    ``test_generated_artifacts_are_up_to_date`` would already fail on a stale
    file, but this names the concrete defect so a regenerated-but-still-broken
    report cannot pass.
    """
    text = COVERAGE_REPORT.read_text(encoding="utf-8")
    row = next(
        line for line in text.splitlines() if line.startswith("| REQ-L2-BL-003 |")
    )
    assert row.count("test_diff_added") == 1, row
