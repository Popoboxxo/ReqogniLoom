"""Reaction-rule expression language (spec 6.1, AC-02). DB-free."""
from __future__ import annotations

from decimal import Decimal

import pytest

from application.filter_ast import (
    FILTER_LIMIT_EXCEEDED,
    FILTER_SYNTAX_ERROR,
    FILTER_UNKNOWN_FIELD,
    FILTER_UNKNOWN_OPERATOR,
    FilterError,
)
from application.filter_dialect import build_capabilities
from application.reaction_rules.capabilities import build_rule_capabilities
from application.reaction_rules.expression import (
    EvaluationError,
    evaluate,
    parse_expression,
)

FIELDS = {"a", "b", "c", "probability", "impact", "title"}
MATRICES = {"risk": {"low": {"high": "medium"}}}


def run(text, values=None, rows=()):
    expr = parse_expression(text, FIELDS)
    return evaluate(expr, values or {}, lambda _t, _d: list(rows), MATRICES)


def parse_error(text) -> FilterError:
    with pytest.raises(FilterError) as info:
        parse_expression(text, FIELDS)
    return info.value


@pytest.mark.parametrize(
    ("text", "values", "expected"),
    [
        ("probability * impact", {"probability": 3, "impact": 4}, 12),
        ("a + b * 2 - -1", {"a": 1, "b": 3}, 8),
        ("(a + b) / 2", {"a": Decimal("1.5"), "b": 2.5}, 2.0),
        ("if(isEmpty(a), 0, a)", {"a": None}, 0),
        ("if(isEmpty(a), 0, a)", {"a": 7}, 7),
        ('matrix("risk","low","high")', {}, "medium"),
        ('matrix("risk", a, "high")', {"a": None}, None),
        ("a + 1", {"a": None}, None),
        ("a + 1", {}, None),
        ("a > 1", {"a": None}, None),
        ('title == ""', {"title": ""}, True),
        ('a in ["x", "y"] && !(b >= 2) || c != 1', {"a": "x", "b": 1, "c": 1}, True),
        ("a and b or not c", {"a": True, "b": False, "c": False}, True),
        ("a && b", {"a": False, "b": None}, False),
        ("a || b", {"a": None, "b": True}, True),
        ("min(a, 2, b)", {"a": 5, "b": 3}, 2),
        ("max(a, b)", {"a": 5, "b": None}, None),
        ("round(a / 3, 2)", {"a": 1}, 0.33),
    ],
)
def test_evaluate(text, values, expected):
    assert run(text, values) == expected


@pytest.mark.parametrize(
    ("func", "rows", "expected"),
    [
        ("sum", [{"cost": 2}, {"cost": 3}], 5),
        ("sum", [], 0),
        ("sum", [{"cost": 2}, {"cost": None}, {}], 2),
        ("count", [{"cost": 2}, {}], 1),
        ("min", [{"cost": 2}, {"cost": 3}], 2),
        ("max", [{"cost": 2}, {"cost": 3}], 3),
        ("max", [], None),
    ],
)
def test_aggregations(func, rows, expected):
    text = f'{func}(linked("derives-from","incoming").cost)'
    assert run(text, rows=rows) == expected


def test_count_of_rows_and_linked_reads():
    expr = parse_expression('count(linked("derives-from","outgoing"))', FIELDS)
    assert expr.linked_reads == {("derives-from", "outgoing", None)}
    assert evaluate(expr, {}, lambda _t, _d: [{}, {}], {}) == 2


def test_static_reads():
    expr = parse_expression(
        'probability * impact + sum(linked("derives-from","incoming").cost)', FIELDS
    )
    assert expr.reads == {"probability", "impact"}
    assert expr.linked_reads == {("derives-from", "incoming", "cost")}
    assert expr.aggregations == 1


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("a / 0", {"a": 1}),
        ("a + 1", {"a": "x"}),
        ("a + 1", {"a": True}),
        ("a < 1", {"a": "x"}),
        ("a && true", {"a": 1}),
        ('matrix("nope","low","high")', {}),
        ('matrix("risk","high","high")', {}),
        ("a * a", {"a": 1e200}),
        ("round(a, 1.5)", {"a": 1}),
    ],
)
def test_evaluation_errors(text, values):
    with pytest.raises(EvaluationError):
        run(text, values)


def test_linked_row_budget():
    with pytest.raises(EvaluationError):
        run('count(linked("derives-from","incoming"))', rows=[{}] * 501)


@pytest.mark.parametrize(
    ("text", "code", "position"),
    [
        ("a + nope", FILTER_UNKNOWN_FIELD, 4),
        ("a" + " " * 512, FILTER_LIMIT_EXCEEDED, 0),
        ('__import__("os")', FILTER_UNKNOWN_OPERATOR, 0),
        ("a.b", FILTER_SYNTAX_ERROR, 1),
        ("", FILTER_SYNTAX_ERROR, 0),
        ("a +", FILTER_SYNTAX_ERROR, 3),
        ('linked("derives-from","incoming")', FILTER_SYNTAX_ERROR, 0),
        ('sum(linked("derives-from","sideways").cost)', FILTER_SYNTAX_ERROR, 26),
        ('sum(linked("derives-from","incoming"))', FILTER_SYNTAX_ERROR, 37),
        ("isEmpty(a, b)", FILTER_SYNTAX_ERROR, 0),
    ],
)
def test_parse_errors(text, code, position):
    error = parse_error(text)
    assert (error.code, error.issues[0].position) == (code, position)


@pytest.mark.parametrize(
    "text",
    [
        " + ".join(['count(linked("derives-from","incoming"))'] * 4),
        "(" * 9 + "a" + ")" * 9,
        "-" * 9 + "a",
        " + ".join(["a"] * 9),  # AST depth 9
        "max(" + ",".join(["a"] * 50) + ")",  # 51 terms
    ],
)
def test_static_limits(text):
    assert parse_error(text).code == FILTER_LIMIT_EXCEEDED


def test_capabilities_include_extended_and_hidden_attributes():
    attributes = [
        {"name": "title", "type": "text", "kind": "core"},
        {"name": "cost", "type": "number", "kind": "extended", "visible": False},
    ]
    assert "cost" not in build_capabilities("Requirement", attributes).fields
    caps = build_rule_capabilities("Requirement", attributes)
    assert set(caps.fields) == {"title", "cost"}
    assert {"sum", "matrix", "isEmpty"} <= set(caps.functions)
    assert caps.link_types["derives-from"] == ("outgoing", "incoming")
    assert caps.link_types["mitigates"] == ("incoming",)
    assert "blocks" in caps.link_types  # wildcard target


# -- fix round 1 --------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("round(1, -999999999999)", {}),
        ("round(1, a)", {"a": 10**12}),
    ],
)
def test_round_digits_are_bounded(text, values):
    with pytest.raises(EvaluationError):
        run(text, values)


@pytest.mark.parametrize(
    ("text", "values", "rows"),
    [
        ("round(a, -308)", {"a": 1.7e308}, []),
        ('sum(linked("derives-from","incoming").cost)', {}, [10**400, 1.5]),
    ],
)
def test_overflow_is_an_evaluation_error(text, values, rows):
    with pytest.raises(EvaluationError):
        run(text, values, [{"cost": cost} for cost in rows])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('contains(title, "ELL")', True),
        ('startsWith(title, "he")', True),
        ('endsWith(title, "x")', False),
    ],
)
def test_cel_string_predicates(text, expected):
    assert run(text, {"title": "Hello"}) is expected


def test_cel_string_escapes():
    assert run(r'''"\n\t\r\q"''') == "\n\t\rq"


@pytest.mark.parametrize("empty", [None, "", [], {}])
@pytest.mark.parametrize(
    "text",
    [
        'contains(a, "x")',
        'startsWith(a, "x")',
        'endsWith("x", a)',
        "!a",
        "a && true",
        "a || false",
        "if(a, 1, 2)",
    ],
)
def test_empty_input_gives_empty_result(text, empty):
    assert run(text, {"a": empty}) is None


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("a == 1", {"a": float("nan")}),
        ("a", {"a": float("inf")}),
        ("a", {"a": 10**16}),
        ("a * a", {"a": 10**8}),
    ],
)
def test_magnitude_is_bounded(text, values):
    with pytest.raises(EvaluationError):
        run(text, values)


def test_oversized_literal_is_rejected():
    assert parse_error("a + " + "9" * 400 + ".0").code == FILTER_LIMIT_EXCEEDED
