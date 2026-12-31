"""Guard against new ratchet tests and widening ratchet baselines (#2670 F8).

Ratchets freeze current counts; they do not prove quality and every new one
adds maintenance cost. This guard pins the existing ratchet test inventory and
the two JSON baselines to their recorded ceilings, so a new ratchet test or a
raised baseline fails in CI instead of silently adding counting mass.
"""
from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_SRC = REPO_ROOT / "frontend" / "src"

FROZEN_RATCHET_TESTS = frozenset(
    {
        "frontend/src/test/design-system-ratchet.test.ts",
        "frontend/src/test/dialog-consistency-ratchet.test.ts",
        "frontend/src/test/explicit-any-ratchet.test.ts",
        "frontend/src/test/ratchet-framework.test.ts",
        "frontend/src/test/theme-contrast.test.ts",
        "frontend/src/test/typecheck-test-ratchet.test.ts",
        "frontend/src/test/ui-ratchet.test.ts",
    }
)

FROZEN_RATCHET_BASELINES = frozenset(
    {
        "frontend/src/test/design-system-ratchet.baseline.json",
        "frontend/src/test/typecheck-test-ratchet.baseline.json",
    }
)


def _relative(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _ratchet_tests() -> set[str]:
    return {
        _relative(path)
        for path in FRONTEND_SRC.rglob("*ratchet*.test.ts*")
        if "node_modules" not in path.parts
    } | {
        "frontend/src/test/theme-contrast.test.ts"
        if (FRONTEND_SRC / "test" / "theme-contrast.test.ts").is_file()
        else ""
    } - {""}


def test_no_new_ratchet_tests() -> None:
    actual = _ratchet_tests()
    added = sorted(actual - FROZEN_RATCHET_TESTS)
    assert not added, (
        "new ratchet test(s) added — #2670 F8 forbids new ratchet tests; express "
        f"the rule as an ESLint/stylelint rule or a regular assertion instead: {added}"
    )


def test_no_new_ratchet_baseline_files() -> None:
    actual = {
        _relative(path)
        for path in FRONTEND_SRC.rglob("*ratchet*.json")
        if "node_modules" not in path.parts
    }
    added = sorted(actual - FROZEN_RATCHET_BASELINES)
    assert not added, f"new ratchet baseline file(s) added: {added}"


def test_typecheck_ratchet_baseline_does_not_grow() -> None:
    data = json.loads(
        (FRONTEND_SRC / "test" / "typecheck-test-ratchet.baseline.json").read_text(
            encoding="utf-8"
        )
    )
    assert data["total"] <= 124, (
        f"typecheck ratchet baseline grew to {data['total']} (ceiling 124)"
    )
    assert sum(data["files"].values()) == data["total"]


def test_design_system_ratchet_ceilings_stay_at_zero() -> None:
    data = json.loads(
        (FRONTEND_SRC / "test" / "design-system-ratchet.baseline.json").read_text(
            encoding="utf-8"
        )
    )
    for name, check in data["checks"].items():
        assert check["maxViolations"] == 0, (
            f"design-system ratchet '{name}' ceiling rose to "
            f"{check['maxViolations']} (must stay 0)"
        )
