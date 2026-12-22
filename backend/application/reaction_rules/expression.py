"""The closed expression language of reaction rules (spec 5 and 6.1).

Syntax-compatible with the ``cel@1`` filter subset, extended by arithmetic, a
fixed function set and aggregations over linked items::

    if(isEmpty(cost), 0, cost) + sum(linked("derives-from","incoming").cost)

No ``eval``: a hand-written recursive descent builds a closed node tree. Parse
problems raise :class:`~application.filter_ast.FilterError`, runtime problems
:class:`EvaluationError`. An empty input gives an empty (``None``) result unless
the operator handles emptiness.
"""
from __future__ import annotations

import operator
import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Final

from django.conf import settings

from application.filter_ast import (
    DEFAULT_LIMITS,
    FILTER_LIMIT_EXCEEDED,
    FILTER_SYNTAX_ERROR,
    FILTER_UNKNOWN_FIELD,
    FILTER_UNKNOWN_OPERATOR,
    FilterError,
    FilterIssue,
)

MAX_AGGREGATIONS: Final = 3
MAX_LINKED_ROWS: Final = 500
#: Bound for every number (literal, field value, result) and for round() digits.
MAX_MAGNITUDE: Final = 1e15
MAX_ROUND_DIGITS: Final = 15
DIRECTIONS: Final = ("outgoing", "incoming")
AGGREGATES: Final = ("sum", "count", "min", "max")
#: Function name -> (minimum, maximum) argument count.
_ARITY: Final[dict[str, tuple[int, int]]] = {
    "if": (3, 3),
    "isEmpty": (1, 1),
    "matrix": (3, 3),
    "min": (1, DEFAULT_LIMITS.max_terms),
    "max": (1, DEFAULT_LIMITS.max_terms),
    "round": (1, 2),
    "contains": (2, 2),
    "startsWith": (2, 2),
    "endsWith": (2, 2),
}
#: cel@1 predicates, case-insensitive like its icontains/istartswith/iendswith.
#: ``matches`` is left out: Python's ``re`` cannot bound backtracking cost.
_PREDICATES: Final = {
    "contains": lambda text, part: part in text,
    "startsWith": str.startswith,
    "endsWith": str.endswith,
}
_ESCAPES: Final = {"n": "\n", "t": "\t", "r": "\r"}
#: Every callable name, for editor capabilities.
FUNCTIONS: Final = tuple(sorted({*_ARITY, *AGGREGATES, "linked"}))

_ORDERING = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}
_ARITHMETIC = {
    "+": operator.add,
    "-": operator.sub,
    "*": operator.mul,
    "/": operator.truediv,
}
_TOKEN = re.compile(
    r"""(?P<space>\s+)
    |(?P<number>\d+(?:\.\d+)?)
    |(?P<ident>[A-Za-z_][A-Za-z0-9_]*)
    |(?P<string>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')
    |(?P<op>==|!=|<=|>=|&&|\|\||[<>!+\-*/()\[\],.])""",
    re.VERBOSE | re.DOTALL,
)


class EvaluationError(Exception):
    """A rule expression failed at runtime (type, division by zero, budget)."""


@dataclass(frozen=True)
class _Node:
    op: str
    args: tuple[_Node, ...] = ()
    value: Any = None


@dataclass(frozen=True)
class Expression:
    """A parsed expression plus its statically derived dependencies."""

    reads: frozenset[str]
    linked_reads: frozenset[tuple[str, str, str | None]]  # (link_type, direction, field)
    aggregations: int
    node: _Node = field(repr=False)


@dataclass(frozen=True)
class _Token:
    kind: str
    value: Any
    start: int


def _error(code: str, message: str, position: int, length: int = 0) -> FilterError:
    return FilterError(FilterIssue(code, message, position, length))


def _syntax(message: str, position: int) -> FilterError:
    return _error(FILTER_SYNTAX_ERROR, message, position)


def _tokenize(text: str) -> list[_Token]:
    if len(text) > DEFAULT_LIMITS.max_expression_length:
        raise _error(
            FILTER_LIMIT_EXCEEDED,
            f"Expression is longer than "
            f"{DEFAULT_LIMITS.max_expression_length} characters",
            0,
        )
    tokens: list[_Token] = []
    index = 0
    while index < len(text):
        match = _TOKEN.match(text, index)
        if match is None:
            raise _syntax(f"Unexpected character {text[index]!r}", index)
        kind, raw = str(match.lastgroup), match.group()
        if kind == "number":
            number = float(raw) if "." in raw else int(raw)
            if number > MAX_MAGNITUDE:
                raise _error(
                    FILTER_LIMIT_EXCEEDED, "Number literal is too large", index
                )
            tokens.append(_Token(kind, number, index))
        elif kind == "string":
            text_value = re.sub(
                r"\\(.)",
                lambda escape: _ESCAPES.get(escape[1], escape[1]),
                raw[1:-1],
                flags=re.DOTALL,
            )
            tokens.append(_Token(kind, text_value, index))
        elif kind != "space":
            tokens.append(_Token(kind, raw, index))
        index = match.end()
    tokens.append(_Token("eof", None, len(text)))
    return tokens


class _Parser:
    def __init__(self, text: str, known_fields: Collection[str]):
        self.tokens = _tokenize(text)
        self.index = 0
        self.nesting = 0
        self.known = known_fields
        self.reads: set[str] = set()
        self.linked_reads: set[tuple[str, str, str | None]] = set()
        self.aggregations = 0

    # -- token helpers ---------------------------------------------------
    def peek(self, offset: int = 0) -> _Token:
        return self.tokens[min(self.index + offset, len(self.tokens) - 1)]

    def advance(self) -> _Token:
        token = self.peek()
        self.index += 1
        return token

    def accept(self, *values: str) -> str | None:
        token = self.peek()
        if token.kind in ("op", "ident") and token.value in values:
            self.advance()
            return str(token.value)
        return None

    def expect(self, value: str) -> None:
        if not self.accept(value):
            raise _syntax(f"Expected '{value}'", self.peek().start)

    def expect_string(self) -> _Token:
        if self.peek().kind != "string":
            raise _syntax("Expected a string literal", self.peek().start)
        return self.advance()

    def nested(self, parse: Callable[[], _Node], position: int) -> _Node:
        """Run *parse* one level deeper, bounding the recursion."""
        self.nesting += 1
        if self.nesting > DEFAULT_LIMITS.max_depth:
            raise _error(
                FILTER_LIMIT_EXCEEDED,
                f"Expression is nested deeper than {DEFAULT_LIMITS.max_depth} levels",
                position,
            )
        node = parse()
        self.nesting -= 1
        return node

    # -- grammar ---------------------------------------------------------
    def disjunction(self) -> _Node:
        node = self.conjunction()
        while self.accept("||", "or"):
            node = _Node("or", (node, self.conjunction()))
        return node

    def conjunction(self) -> _Node:
        node = self.negation()
        while self.accept("&&", "and"):
            node = _Node("and", (node, self.negation()))
        return node

    def negation(self) -> _Node:
        start = self.peek().start
        if self.accept("!", "not"):
            return _Node("not", (self.nested(self.negation, start),))
        return self.comparison()

    def comparison(self) -> _Node:
        node = self.additive()
        if self.accept("in"):
            return _Node("in", (node, *self.items("[", "]")))
        op = self.accept("==", "!=", *_ORDERING)
        return _Node(op, (node, self.additive())) if op else node

    def additive(self) -> _Node:
        node = self.term()
        while op := self.accept("+", "-"):
            node = _Node(op, (node, self.term()))
        return node

    def term(self) -> _Node:
        node = self.unary()
        while op := self.accept("*", "/"):
            node = _Node(op, (node, self.unary()))
        return node

    def unary(self) -> _Node:
        start = self.peek().start
        if self.accept("-"):
            return _Node("neg", (self.nested(self.unary, start),))
        return self.primary()

    def items(self, opening: str, closing: str) -> tuple[_Node, ...]:
        start = self.peek().start
        self.expect(opening)
        nodes: list[_Node] = []
        if self.accept(closing):
            return ()
        while True:
            nodes.append(self.nested(self.disjunction, start))
            if not self.accept(","):
                self.expect(closing)
                return tuple(nodes)

    def primary(self) -> _Node:
        token = self.peek()
        if token.kind in ("number", "string"):
            self.advance()
            return _Node("lit", value=token.value)
        if token.kind == "ident":
            if self.peek(1).value == "(" and self.peek(1).kind == "op":
                return self.call()
            self.advance()
            if token.value in ("true", "false"):
                return _Node("lit", value=token.value == "true")
            if token.value not in self.known:
                raise _error(
                    FILTER_UNKNOWN_FIELD,
                    f"Unknown field '{token.value}'",
                    token.start,
                    len(token.value),
                )
            self.reads.add(token.value)
            return _Node("field", value=token.value)
        if self.accept("("):
            node = self.nested(self.disjunction, token.start)
            self.expect(")")
            return node
        raise _syntax("Expected a value", token.start)

    def call(self) -> _Node:
        token = self.advance()
        name = str(token.value)
        if name == "linked":
            raise _syntax(
                "linked() is only allowed inside sum, count, min or max", token.start
            )
        following = self.peek(1)
        if name in AGGREGATES and following.value == "linked":
            return self.aggregation(name)
        if name not in _ARITY:
            raise _error(
                FILTER_UNKNOWN_OPERATOR,
                f"Unknown function '{name}'; allowed are {', '.join(FUNCTIONS)}",
                token.start,
                len(name),
            )
        args = self.items("(", ")")
        low, high = _ARITY[name]
        if not low <= len(args) <= high:
            raise _syntax(f"Wrong number of arguments for {name}()", token.start)
        return _Node("call", args, name)

    def aggregation(self, name: str) -> _Node:
        self.expect("(")
        self.expect("linked")
        self.expect("(")
        link_type = str(self.expect_string().value)
        self.expect(",")
        direction = self.expect_string()
        if direction.value not in DIRECTIONS:
            raise _syntax("Direction must be 'outgoing' or 'incoming'", direction.start)
        self.expect(")")
        attribute = None
        # count() works on the rows themselves; the others need a field.
        if self.accept("."):
            if self.peek().kind != "ident":
                raise _syntax("Expected a field name", self.peek().start)
            attribute = str(self.advance().value)
        elif name != "count":
            raise _syntax(f"{name}() needs a field: linked(...).field", self.peek().start)
        self.expect(")")
        self.aggregations += 1
        self.linked_reads.add((link_type, str(direction.value), attribute))
        return _Node("agg", value=(name, link_type, str(direction.value), attribute))


def _size_and_depth(node: _Node) -> tuple[int, int]:
    children = [_size_and_depth(child) for child in node.args]
    return (
        1 + sum(size for size, _ in children),
        1 + max((depth for _, depth in children), default=0),
    )


def parse_expression(text: str, known_fields: Collection[str]) -> Expression:
    """Parse *text* against *known_fields*; raise :class:`FilterError` if invalid.

    Fields behind ``linked(...)`` belong to other item types and are not checked
    against *known_fields*.
    """
    parser = _Parser(text, known_fields)
    node = parser.disjunction()
    end = parser.peek()
    if end.kind != "eof":
        raise _syntax(f"Unexpected token {end.value!r}", end.start)
    size, depth = _size_and_depth(node)
    max_aggregations = getattr(
        settings, "REACTION_RULES_MAX_AGGREGATIONS", MAX_AGGREGATIONS
    )
    for value, limit, what in (
        (depth, DEFAULT_LIMITS.max_depth, "nesting levels"),
        (size, DEFAULT_LIMITS.max_terms, "terms"),
        (parser.aggregations, max_aggregations, "aggregations"),
    ):
        if value > limit:
            raise _error(
                FILTER_LIMIT_EXCEEDED,
                f"Expression has more than {limit} {what}",
                end.start,
            )
    return Expression(
        reads=frozenset(parser.reads),
        linked_reads=frozenset(parser.linked_reads),
        aggregations=parser.aggregations,
        node=node,
    )


def _is_empty(value: Any) -> bool:
    return value is None or value in ("", [], {})


def _number(value: Any) -> int | float:
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EvaluationError(f"Expected a number, got {type(value).__name__}")
    # Written as "not <=" so that NaN and infinity fail too.
    if not abs(value) <= MAX_MAGNITUDE:
        raise EvaluationError("Number is not finite or out of range")
    return value


def _boolean(value: Any) -> bool | None:
    if _is_empty(value):
        return None
    if isinstance(value, bool):
        return value
    raise EvaluationError(f"Expected true or false, got {type(value).__name__}")


def _equal(left: Any, right: Any) -> bool:
    # Python treats True == 1; a rule must not.
    return isinstance(left, bool) == isinstance(right, bool) and left == right


def evaluate(
    expr: Expression,
    values: Mapping[str, Any],
    linked: Callable[[str, str], list[Mapping[str, Any]]],
    matrices: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> Any:
    """Evaluate *expr*; ``None`` means "no value".

    Args:
        values: Attribute values of the item itself.
        linked: ``(link_type, direction)`` -> value mappings of the linked items.
        matrices: ``name -> row -> column -> value``.

    Raises:
        EvaluationError: wrong type, division by zero, unknown matrix cell or
            more linked rows than the budget allows.
    """

    def aggregate(name: str, link_type: str, direction: str, attribute: str | None):
        rows = linked(link_type, direction)
        limit = getattr(settings, "REACTION_RULES_MAX_LINKED_ROWS", MAX_LINKED_ROWS)
        if len(rows) > limit:
            raise EvaluationError(f"More than {limit} linked items")
        if attribute is None:
            return len(rows)
        found = [
            row[attribute] for row in rows if not _is_empty(row.get(attribute))
        ]
        if name == "count":
            return len(found)
        numbers = [_number(value) for value in found]
        if name == "sum":
            return _number(sum(numbers))
        if not numbers:
            return None
        return min(numbers) if name == "min" else max(numbers)

    def call(name: str, args: tuple[_Node, ...]) -> Any:
        if name == "if":
            condition = _boolean(walk(args[0]))
            if condition is None:
                return None
            return walk(args[1] if condition else args[2])
        results = [walk(arg) for arg in args]
        if name in _PREDICATES:
            if any(_is_empty(result) for result in results):
                return None
            if not all(isinstance(result, str) for result in results):
                raise EvaluationError(f"{name}() expects strings")
            return _PREDICATES[name](*(result.upper() for result in results))
        if name == "isEmpty":
            return _is_empty(results[0])
        if any(_is_empty(result) for result in results):
            return None
        if name == "matrix":
            matrix, row, column = results
            try:
                return matrices[matrix][row][column]
            except (KeyError, TypeError):
                raise EvaluationError(
                    f"No matrix value for {matrix!r}, {row!r}, {column!r}"
                ) from None
        if name == "round":
            digits = results[1] if len(results) == 2 else None
            if digits is not None and (
                type(digits) is not int or abs(digits) > MAX_ROUND_DIGITS
            ):
                raise EvaluationError(
                    f"round() expects whole digits up to {MAX_ROUND_DIGITS}"
                )
            return round(_number(results[0]), digits)
        numbers = [_number(result) for result in results]
        return min(numbers) if name == "min" else max(numbers)

    def walk(node: _Node) -> Any:
        result = step(node)
        if isinstance(result, (int, float, Decimal)) and not isinstance(result, bool):
            return _number(result)
        return result

    def step(node: _Node) -> Any:
        op = node.op
        if op == "lit":
            return node.value
        if op == "field":
            return values.get(node.value)
        if op == "agg":
            return aggregate(*node.value)
        if op == "call":
            return call(node.value, node.args)
        if op in ("and", "or"):
            # Three-valued logic: a deciding operand wins over an empty one.
            deciding = op == "or"
            left = _boolean(walk(node.args[0]))
            if left is deciding:
                return deciding
            right = _boolean(walk(node.args[1]))
            if right is deciding:
                return deciding
            return None if left is None or right is None else not deciding

        results = [walk(arg) for arg in node.args]
        first = results[0]
        if first is None:
            return None
        if op == "in":
            return any(_equal(first, item) for item in results[1:])
        if op == "not":
            operand = _boolean(first)
            return None if operand is None else not operand
        if op == "neg":
            return None if _is_empty(first) else -_number(first)
        second = results[1]
        if second is None:
            return None
        if op in ("==", "!="):
            return _equal(first, second) == (op == "==")
        if _is_empty(first) or _is_empty(second):
            return None
        if op in _ORDERING:
            if not (isinstance(first, str) and isinstance(second, str)):
                first, second = _number(first), _number(second)
            return _ORDERING[op](first, second)
        return _ARITHMETIC[op](_number(first), _number(second))

    try:
        return walk(expr.node)
    except ArithmeticError as exc:  # division by zero, overflow
        raise EvaluationError(str(exc)) from exc
