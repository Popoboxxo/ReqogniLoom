"""Exchangeable filter-language layer — the dialect adapter (issue #2224).

The *what*: one representative list endpoint accepts a textual filter
expression. The *how* is deliberately pluggable: a :class:`FilterDialect` only
has to turn its concrete syntax into the dialect-neutral AST of
:mod:`application.filter_ast`. Everything after that — the field allow-list,
type coercion, workflow-state projection and the Django ``Q`` — lives in
:func:`application.table_filter_dsl.compile_filter_node`, which knows no
dialect. Swapping CEL for SCIM/OData/JSON-Logic is therefore one registry
entry plus one parser; views, serializers and the compiler stay untouched.

``cel@1`` implements a **documented subset** of Common Expression Language::

    status in ["draft", "proposed"] && (priority >= 2 || title == "")
    not (contains(title, "tmp")) && level <= 3
    startsWith(uid, "REQ-L1-") && category != "Non-Functional"

Supported: comparisons (``== != < <= > >=``), ``in [..]``, ``&&``/``and``,
``||``/``or``, ``!``/``not``, parentheses, string/number/bool literals, field
references and the allow-listed predicates ``contains``, ``startsWith``,
``endsWith`` and ``matches``. Not supported (and rejected with a typed error, not
a crash): arithmetic, arbitrary function calls, dotted/traversal paths,
``timestamp()`` and the CEL ``?:``/``[]`` accessors.

Why a hand-written parser instead of the ``cel-python`` package: the dependency
is not part of the deployment image, and the security requirement is *no
arbitrary evaluation* — this parser only ever produces the closed AST above. The
adapter boundary is what makes a later switch to ``cel-python`` a local change.

Safety properties (issue #2224 is a security issue first):

* **No ``eval``/``exec`` anywhere**; the parser is a closed recursive descent
  over a fixed token alphabet.
* **Allow-list first.** A field is only reachable when the capability document
  names it *and* the operator is in that field's operator set. Dotted access,
  ``__`` traversal, quotes and ``;`` are syntax/token errors, never passed on.
* **Limits before work** — expression length, node count and depth are checked
  before any ORM path is derived (:class:`FilterLimits`).
* **Typed errors with a position** — every rejection is a
  :class:`FilterError` carrying :class:`FilterIssue` objects; the REST layer
  answers 400 with the code and the 0-based offset.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Protocol, runtime_checkable

from application.filter_ast import (
    DEFAULT_LIMITS,
    FILTER_LIMIT_EXCEEDED,
    FILTER_SYNTAX_ERROR,
    FILTER_TYPE_MISMATCH,
    FILTER_UNKNOWN_DIALECT,
    FILTER_UNKNOWN_FIELD,
    FILTER_UNKNOWN_OPERATOR,
    FILTER_UNKNOWN_VALUE,
    And,
    Call,
    Compare,
    FilterError,
    FilterIssue,
    FilterLimits,
    FilterNode,
    InList,
    Not,
    Or,
    count_nodes,
    depth_of,
)
from application.table_filter_dsl import PSEUDO_FIELDS, TABLE_ITEM_TYPES

__all__ = [
    "DEFAULT_DIALECT_ID",
    "FILTER_DIALECTS",
    "CelDialect",
    "FilterCapabilities",
    "FilterDialect",
    "FilterField",
    "build_capabilities",
    "get_dialect",
    "list_dialects",
    "register_dialect",
]

#: The dialect every endpoint uses unless the caller names another one.
DEFAULT_DIALECT_ID: Final = "cel@1"

#: Workflow values that belong to the *lifecycle* axis, not the workflow axis.
#: ``status == "outdated"`` is a category error: the two axes are independent
#: (#2223), and the soft-delete flag is addressed by ``lifecycle_status``.
_LIFECYCLE_STATE_NAMES: Final[frozenset[str]] = frozenset(
    {"outdated", "archived", "deleted"}
)

#: Neutral operator sets per attribute type, expressed in CEL spelling. These
#: are *syntax* capabilities (what the language may write); the compiler still
#: re-validates against the same field before deriving an ORM path.
_OPERATORS_BY_TYPE: dict[str, tuple[str, ...]] = {
    "text": ("==", "!=", "in", "contains", "startsWith", "endsWith", "matches"),
    "textarea": ("==", "!=", "in", "contains", "startsWith", "endsWith", "matches"),
    "enum": ("==", "!=", "in"),
    "multi-enum": ("==", "!=", "in"),
    "number": ("==", "!=", "<", "<=", ">", ">=", "in"),
    "date": ("==", "!=", "<", "<=", ">", ">=", "in"),
    "boolean": ("==", "!="),
    "reference": ("==", "!=", "in"),
    "user": ("==", "!=", "in"),
    "actor": ("==", "!=", "in"),
}

#: String predicates the language accepts, and the AST node they produce.
_PREDICATES: Final[frozenset[str]] = frozenset(
    {"contains", "startsWith", "endsWith", "matches"}
)

_COMPARE_OPS: Final[frozenset[str]] = frozenset({"==", "!=", "<", "<=", ">", ">="})

#: Upper bound for a ``matches`` pattern. Django compiles it to a database-side
#: regex; a very long pattern is the cheap part of a regex denial-of-service, so
#: it is refused before the query is built.
MAX_PATTERN_LENGTH: Final = 200


@dataclass(frozen=True)
class FilterField:
    """One field the dialect may reference, with its type and operators."""

    name: str
    type: str
    operators: tuple[str, ...]
    kind: str = "core"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.type,
            "kind": self.kind,
            "operators": list(self.operators),
        }


@dataclass(frozen=True)
class FilterCapabilities:
    """The field/operator matrix a dialect validates against.

    Built from the workspace's resolved attribute definition (never from the
    model), so an attribute that is hidden/absent can never be filtered.
    """

    item_type: str
    fields: Mapping[str, FilterField] = field(default_factory=dict)
    limits: FilterLimits = DEFAULT_LIMITS

    def has_field(self, name: str) -> bool:
        return name in self.fields

    def get_field(self, name: str) -> FilterField | None:
        return self.fields.get(name)

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_type": self.item_type,
            "fields": [
                self.fields[name].to_dict() for name in sorted(self.fields)
            ],
            "limits": self.limits.to_dict(),
        }


def build_capabilities(
    item_type: str, attributes: Sequence[Mapping[str, Any]]
) -> FilterCapabilities:
    """Build the capability document from a resolved attribute list.

    The operator set follows the same type table as the JSON DSL
    (:data:`application.table_filter_dsl.FILTER_OPERATORS_BY_TYPE`), widened by
    the comparison operators CEL exposes. A workflow-owned attribute
    (``editable == "workflow"``, i.e. ``status``) supports the three value
    operators only; ``criteria-list``/``widget`` support none and are therefore
    not filterable.
    """
    if item_type not in TABLE_ITEM_TYPES:
        known = ", ".join(sorted(TABLE_ITEM_TYPES))
        raise FilterError(
            FilterIssue(
                FILTER_UNKNOWN_FIELD,
                f"Unknown item type '{item_type}'; the table covers {known}",
                0,
            )
        )
    fields: dict[str, FilterField] = {}
    for attribute in attributes:
        name = str(attribute.get("name", ""))
        if not name:
            continue
        # The capability document is the *visible* field set (issue #2224):
        # an attribute the workspace hid from the form/list must not become
        # filterable just because it still exists in the definition.
        if attribute.get("visible", True) is False:
            continue
        value_type = str(attribute.get("type", ""))
        kind = str(attribute.get("kind", "core"))
        if attribute.get("editable") == "workflow":
            operators: tuple[str, ...] = ("==", "!=", "in")
        else:
            operators = _OPERATORS_BY_TYPE.get(value_type, ())
        if not operators:
            continue
        fields[name] = FilterField(
            name=name, type=value_type, operators=operators, kind=kind
        )

    for name, spec in PSEUDO_FIELDS.get(item_type, {}).items():
        pseudo_type = str(spec.get("type", "text"))
        if name == "level":
            operators = ("==", "!=", "<", "<=", ">", ">=")
        else:
            operators = ("==", "!=")
        fields[name] = FilterField(
            name=name, type=pseudo_type, operators=operators, kind="pseudo"
        )

    return FilterCapabilities(item_type=item_type, fields=fields)


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

_IDENT_START = re.compile(r"[A-Za-z_]")
_IDENT_REST = re.compile(r"[A-Za-z0-9_]*")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")

_TOKEN_IDENT = "IDENT"
_TOKEN_STRING = "STRING"
_TOKEN_NUMBER = "NUMBER"
_TOKEN_OP = "OP"
_TOKEN_LPAREN = "LPAREN"
_TOKEN_RPAREN = "RPAREN"
_TOKEN_LBRACKET = "LBRACKET"
_TOKEN_RBRACKET = "RBRACKET"
_TOKEN_COMMA = "COMMA"
_TOKEN_EOF = "EOF"

_TWO_CHAR_OPS: Final[frozenset[str]] = frozenset({"==", "!=", "<=", ">=", "&&", "||"})
_ONE_CHAR_OPS: Final[frozenset[str]] = frozenset({"<", ">", "!", "-"})


@dataclass(frozen=True)
class _Token:
    kind: str
    value: Any
    start: int


def _syntax(message: str, position: int) -> FilterError:
    return FilterError(FilterIssue(FILTER_SYNTAX_ERROR, message, position))


def _tokenize(expression: str, limits: FilterLimits) -> list[_Token]:
    if len(expression) > limits.max_expression_length:
        raise FilterError(
            FilterIssue(
                FILTER_LIMIT_EXCEEDED,
                f"Filter expression is longer than "
                f"{limits.max_expression_length} characters",
                0,
            )
        )

    tokens: list[_Token] = []
    index = 0
    length = len(expression)
    while index < length:
        char = expression[index]
        if char.isspace():
            index += 1
            continue
        if char in ("'", '"'):
            quote = char
            start = index
            index += 1
            buffer: list[str] = []
            while index < length and expression[index] != quote:
                current = expression[index]
                if current == "\\":
                    index += 1
                    if index >= length:
                        raise _syntax("Unterminated string literal", start)
                    escaped = expression[index]
                    buffer.append(
                        {
                            "n": "\n",
                            "t": "\t",
                            "r": "\r",
                            "\\": "\\",
                            "'": "'",
                            '"': '"',
                        }.get(escaped, escaped)
                    )
                else:
                    buffer.append(current)
                index += 1
            if index >= length:
                raise _syntax("Unterminated string literal", start)
            index += 1  # closing quote
            tokens.append(_Token(_TOKEN_STRING, "".join(buffer), start))
            continue
        if char.isdigit():
            match = _NUMBER.match(expression, index)
            assert match is not None
            raw = match.group(0)
            value: int | float = float(raw) if "." in raw else int(raw)
            tokens.append(_Token(_TOKEN_NUMBER, value, index))
            index = match.end()
            continue
        if _IDENT_START.match(char):
            match = _IDENT_REST.match(expression, index + 1)
            end = match.end() if match else index + 1
            tokens.append(_Token(_TOKEN_IDENT, expression[index:end], index))
            index = end
            continue
        two = expression[index : index + 2]
        if two in _TWO_CHAR_OPS:
            tokens.append(_Token(_TOKEN_OP, two, index))
            index += 2
            continue
        if char in _ONE_CHAR_OPS:
            tokens.append(_Token(_TOKEN_OP, char, index))
            index += 1
            continue
        if char == "(":
            tokens.append(_Token(_TOKEN_LPAREN, char, index))
            index += 1
            continue
        if char == ")":
            tokens.append(_Token(_TOKEN_RPAREN, char, index))
            index += 1
            continue
        if char == "[":
            tokens.append(_Token(_TOKEN_LBRACKET, char, index))
            index += 1
            continue
        if char == "]":
            tokens.append(_Token(_TOKEN_RBRACKET, char, index))
            index += 1
            continue
        if char == ",":
            tokens.append(_Token(_TOKEN_COMMA, char, index))
            index += 1
            continue
        # Anything else (``.``, ``;``, ``$``, ``{`` …) is a syntax error and is
        # never forwarded to the ORM. This is the traversal/injection barrier.
        raise _syntax(f"Unexpected character {char!r}", index)

    tokens.append(_Token(_TOKEN_EOF, None, length))
    return tokens


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


class _CelParser:
    """Recursive-descent parser for the supported CEL subset."""

    def __init__(self, expression: str, caps: FilterCapabilities):
        self._caps = caps
        self._limits = caps.limits
        self._tokens = _tokenize(expression, self._limits)
        self._index = 0
        self._nesting = 0

    def _enter_nesting(self, position: int) -> None:
        self._nesting += 1
        if self._nesting > self._limits.max_depth:
            raise FilterError(
                FilterIssue(
                    FILTER_LIMIT_EXCEEDED,
                    f"Filter is nested deeper than {self._limits.max_depth} levels",
                    position,
                )
            )

    def _leave_nesting(self) -> None:
        self._nesting = max(0, self._nesting - 1)

    # -- token helpers ---------------------------------------------------
    def _peek(self, offset: int = 0) -> _Token:
        position = min(self._index + offset, len(self._tokens) - 1)
        return self._tokens[position]

    def _advance(self) -> _Token:
        token = self._tokens[self._index]
        if token.kind != _TOKEN_EOF:
            self._index += 1
        return token

    def _match_keyword(self, keyword: str) -> bool:
        token = self._peek()
        if token.kind == _TOKEN_IDENT and token.value == keyword:
            self._advance()
            return True
        return False

    def _match_op(self, op: str) -> bool:
        token = self._peek()
        if token.kind == _TOKEN_OP and token.value == op:
            self._advance()
            return True
        return False

    def _expect(self, kind: str, message: str) -> _Token:
        token = self._peek()
        if token.kind != kind:
            raise _syntax(message, token.start)
        return self._advance()

    # -- grammar ---------------------------------------------------------
    def parse(self) -> FilterNode:
        if self._peek().kind == _TOKEN_EOF:
            raise _syntax("Filter expression is empty", 0)
        node = self._parse_or()
        trailing = self._peek()
        if trailing.kind != _TOKEN_EOF:
            raise _syntax(
                f"Unexpected token {trailing.value!r} after the expression",
                trailing.start,
            )
        if depth_of(node) > self._limits.max_depth:
            raise FilterError(
                FilterIssue(
                    FILTER_LIMIT_EXCEEDED,
                    f"Filter is nested deeper than {self._limits.max_depth} levels",
                    trailing.start,
                )
            )
        if count_nodes(node) > self._limits.max_terms:
            raise FilterError(
                FilterIssue(
                    FILTER_LIMIT_EXCEEDED,
                    f"Filter has more than {self._limits.max_terms} terms",
                    trailing.start,
                )
            )
        return node

    def _parse_or(self) -> FilterNode:
        node = self._parse_and()
        while True:
            if self._match_op("||") or self._match_keyword("or"):
                right = self._parse_and()
                node = Or(node, right, position=node.position)
            else:
                return node

    def _parse_and(self) -> FilterNode:
        node = self._parse_unary()
        while True:
            if self._match_op("&&") or self._match_keyword("and"):
                right = self._parse_unary()
                node = And(node, right, position=node.position)
            else:
                return node

    def _parse_unary(self) -> FilterNode:
        token = self._peek()
        if (token.kind == _TOKEN_OP and token.value == "!") or (
            token.kind == _TOKEN_IDENT and token.value == "not"
        ):
            self._advance()
            self._enter_nesting(token.start)
            try:
                return Not(self._parse_unary(), position=token.start)
            finally:
                self._leave_nesting()
        return self._parse_primary()

    def _parse_primary(self) -> FilterNode:
        token = self._peek()
        if token.kind == _TOKEN_LPAREN:
            self._advance()
            self._enter_nesting(token.start)
            try:
                node = self._parse_or()
            finally:
                self._leave_nesting()
            self._expect(_TOKEN_RPAREN, "Expected ')'")
            return node
        return self._parse_predicate()

    def _parse_predicate(self) -> FilterNode:
        token = self._peek()
        if token.kind != _TOKEN_IDENT:
            raise _syntax("Expected a field name", token.start)
        name = str(token.value)
        # Function call: <predicate>(<field>, <literal>)
        if self._peek(1).kind == _TOKEN_LPAREN:
            return self._parse_call()
        field_spec = self._resolve_field(name, token.start)
        self._advance()

        if self._match_keyword("in"):
            values = self._parse_list()
            self._assert_operator(field_spec, "in", token.start)
            return InList(name, values, position=token.start)

        op_token = self._peek()
        if op_token.kind != _TOKEN_OP or op_token.value not in _COMPARE_OPS:
            raise _syntax(
                f"Expected a comparison operator after field '{name}'",
                op_token.start,
            )
        self._advance()
        self._assert_operator(field_spec, str(op_token.value), token.start)
        value, value_position = self._parse_literal()
        self._assert_value(field_spec, op_token.value, value, value_position)
        return Compare(name, str(op_token.value), value, position=token.start)

    def _parse_call(self) -> FilterNode:
        name_token = self._advance()
        name = str(name_token.value)
        if name not in _PREDICATES:
            raise FilterError(
                FilterIssue(
                    FILTER_UNKNOWN_OPERATOR,
                    f"Unknown function '{name}'; allowed are "
                    f"{', '.join(sorted(_PREDICATES))}",
                    name_token.start,
                )
            )
        self._expect(_TOKEN_LPAREN, "Expected '(' after the function name")
        field_token = self._expect(_TOKEN_IDENT, "Expected a field name")
        field_spec = self._resolve_field(str(field_token.value), field_token.start)
        self._expect(_TOKEN_COMMA, "Expected ',' between the function arguments")
        value, value_position = self._parse_literal()
        self._expect(_TOKEN_RPAREN, "Expected ')' after the function arguments")
        if not isinstance(value, str):
            raise FilterError(
                FilterIssue(
                    FILTER_TYPE_MISMATCH,
                    f"{name}() expects a string argument",
                    value_position,
                )
            )
        if field_spec.type not in ("text", "textarea"):
            raise FilterError(
                FilterIssue(
                    FILTER_TYPE_MISMATCH,
                    f"{name}() is only allowed on text fields; '{field_spec.name}' "
                    f"is {field_spec.type}",
                    field_token.start,
                )
            )
        if name == "matches" and len(value) > MAX_PATTERN_LENGTH:
            raise FilterError(
                FilterIssue(
                    FILTER_LIMIT_EXCEEDED,
                    f"Pattern is longer than {MAX_PATTERN_LENGTH} characters",
                    value_position,
                )
            )
        return Call(name, field_spec.name, (value,), position=name_token.start)

    def _parse_list(self) -> tuple[Any, ...]:
        self._expect(_TOKEN_LBRACKET, "Expected '[' after 'in'")
        values: list[Any] = []
        if self._peek().kind == _TOKEN_RBRACKET:
            self._advance()
            return tuple(values)
        while True:
            value, _position = self._parse_literal()
            values.append(value)
            if self._peek().kind == _TOKEN_COMMA:
                self._advance()
                continue
            self._expect(_TOKEN_RBRACKET, "Expected ']' or ',' in the value list")
            return tuple(values)

    def _parse_literal(self) -> tuple[Any, int]:
        token = self._peek()
        if token.kind == _TOKEN_STRING:
            self._advance()
            return token.value, token.start
        if token.kind == _TOKEN_NUMBER:
            self._advance()
            return token.value, token.start
        if token.kind == _TOKEN_OP and token.value == "-":
            self._advance()
            number = self._expect(_TOKEN_NUMBER, "Expected a number after '-'")
            return -number.value, token.start
        if token.kind == _TOKEN_IDENT and token.value in ("true", "false"):
            self._advance()
            return token.value == "true", token.start
        raise _syntax("Expected a literal value", token.start)

    # -- validation ------------------------------------------------------
    def _resolve_field(self, name: str, position: int) -> FilterField:
        spec = self._caps.get_field(name)
        if spec is None:
            known = ", ".join(sorted(self._caps.fields))
            raise FilterError(
                FilterIssue(
                    FILTER_UNKNOWN_FIELD,
                    f"Unknown field '{name}' for {self._caps.item_type}; "
                    f"filterable fields are {known or '(none)'}",
                    position,
                    length=len(name),
                )
            )
        return spec

    def _assert_operator(self, spec: FilterField, op: str, position: int) -> None:
        if op in spec.operators:
            return
        allowed = ", ".join(spec.operators) or "(none)"
        raise FilterError(
            FilterIssue(
                FILTER_TYPE_MISMATCH,
                f"Operator '{op}' is not allowed on field '{spec.name}' "
                f"({spec.type}); allowed: {allowed}",
                position,
                length=len(spec.name),
            )
        )

    def _assert_value(
        self, spec: FilterField, op: str, value: Any, position: int
    ) -> None:
        # Values are type-checked by the compiler as well; this early check gives
        # the builder a precise position before any queryset is built.
        if spec.type == "number" and (
            isinstance(value, bool) or not isinstance(value, (int, float))
        ):
            raise FilterError(
                FilterIssue(
                    FILTER_TYPE_MISMATCH,
                    f"Field '{spec.name}' expects a number",
                    position,
                )
            )
        if spec.type == "boolean" and not isinstance(value, bool):
            raise FilterError(
                FilterIssue(
                    FILTER_TYPE_MISMATCH,
                    f"Field '{spec.name}' expects true or false",
                    position,
                )
            )
        if spec.type in ("text", "textarea") and not isinstance(value, str):
            raise FilterError(
                FilterIssue(
                    FILTER_TYPE_MISMATCH,
                    f"Field '{spec.name}' expects a string",
                    position,
                )
            )
        if (
            op in ("==", "!=")
            and spec.type in ("enum", "reference", "user", "actor")
            and not isinstance(value, str)
        ):
            raise FilterError(
                FilterIssue(
                    FILTER_TYPE_MISMATCH,
                    f"Field '{spec.name}' expects a string value",
                    position,
                )
            )
        if spec.type == "date" and not isinstance(value, str):
            raise FilterError(
                FilterIssue(
                    FILTER_TYPE_MISMATCH,
                    f"Field '{spec.name}' expects an ISO-8601 date string",
                    position,
                )
            )
        if (
            spec.name == "status"
            and isinstance(value, str)
            and value in _LIFECYCLE_STATE_NAMES
        ):
            raise FilterError(
                FilterIssue(
                    FILTER_UNKNOWN_VALUE,
                    f"'{value}' is a lifecycle state, not a workflow state. "
                    "Use the lifecycle filter (lifecycle_status) instead of "
                    f"status {op} \"{value}\".",
                    position,
                )
            )


@runtime_checkable
class FilterDialect(Protocol):
    """One concrete filter language.

    A dialect only parses; it never touches Django or the database. Adding a
    language means implementing this protocol and registering it — no view,
    serializer or MCP tool changes.
    """

    id: str
    label: str

    def parse(self, expression: str, caps: FilterCapabilities) -> FilterNode:
        """Return the neutral AST, or raise :class:`FilterError`."""
        ...


@dataclass(frozen=True)
class CelDialect:
    """The ``cel@1`` dialect: a safe, documented subset of CEL."""

    id: str = DEFAULT_DIALECT_ID
    label: str = "CEL"

    def parse(self, expression: str, caps: FilterCapabilities) -> FilterNode:
        return _CelParser(expression, caps).parse()


#: Process-wide dialect registry. ``cel@1`` is the default; a second language is
#: one entry here — the compiler and every transport stay unchanged.
FILTER_DIALECTS: dict[str, FilterDialect] = {}


def register_dialect(dialect: FilterDialect) -> None:
    """Register *dialect* under its ``id`` (idempotent for the same object)."""
    if not isinstance(dialect, FilterDialect):  # pragma: no cover - defensive
        raise FilterError(
            FilterIssue(FILTER_UNKNOWN_DIALECT, "Not a filter dialect", 0)
        )
    FILTER_DIALECTS[dialect.id] = dialect


register_dialect(CelDialect())


def get_dialect(dialect_id: str | None) -> FilterDialect:
    """Return the dialect named by *dialect_id*, or the default.

    Raises:
        FilterError: ``FILTER_UNKNOWN_DIALECT`` for an unregistered id (400,
            never a 500).
    """
    resolved = dialect_id or DEFAULT_DIALECT_ID
    dialect = FILTER_DIALECTS.get(resolved)
    if dialect is None:
        known = ", ".join(sorted(FILTER_DIALECTS))
        raise FilterError(
            FilterIssue(
                FILTER_UNKNOWN_DIALECT,
                f"Unknown filter dialect '{resolved}'; available: {known}",
                0,
            )
        )
    return dialect


def list_dialects() -> list[dict[str, str]]:
    """Return the registry as the ``/filters/dialects/`` payload."""
    return [
        {
            "id": dialect.id,
            "label": dialect.label,
            "status": "default" if dialect.id == DEFAULT_DIALECT_ID else "available",
        }
        for dialect in sorted(FILTER_DIALECTS.values(), key=lambda item: item.id)
    ]
