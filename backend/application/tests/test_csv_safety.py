"""Unit tests for shared CSV formula-injection neutralisation (M-270)."""
from __future__ import annotations

import pytest

from application.csv_safety import CSV_FORMULA_TRIGGERS, neutralize_csv_formula


@pytest.mark.parametrize(
    "value",
    ["=cmd|' /C calc'!A1", "+1", "-1", "@SUM(A1:A2)", "\t=cmd", "\r=cmd", "\n=cmd", "  =cmd"],
)
def test_formula_like_cells_are_prefixed(value: str) -> None:
    assert neutralize_csv_formula(value) == "'" + value


@pytest.mark.parametrize("value", ["plain text", "", "123", 123, None])
def test_plain_values_are_unchanged(value: object) -> None:
    assert neutralize_csv_formula(value) == value


def test_newline_is_a_formula_trigger() -> None:
    assert "\n" in CSV_FORMULA_TRIGGERS
