"""Dialect-neutral filter AST and the typed filter error model (issue #2224).

This module is the contract between a *filter dialect* (a parser for one
concrete filter language, e.g. CEL) and the single *compiler* that turns the
tree into a Django ``Q`` (:func:`application.table_filter_dsl.compile_filter_node`).

Nothing here knows CEL, Django or SQL: it is a leaf module, imported by both the
dialect and the compiler, so a second dialect can be added without touching
either. The node set is deliberately small and closed:

    And(left, right)          logical AND
    Or(left, right)           logical OR
    Not(operand)              logical NOT
    Compare(field, op, value) comparison against one literal
    InList(field, values)     membership in a literal list
    Call(name, field, args)   allow-listed string predicate on one field

Every node carries the 0-based source ``position`` of the offending token so a
client can point at the exact character. Errors are never exceptions from the
parser's point of view: :class:`FilterError` carries a list of
:class:`FilterIssue` objects, each with a stable machine-readable ``code``,
a human-readable ``message`` and a ``position``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final, Literal

__all__ = [
    "DEFAULT_LIMITS",
    "FILTER_AMBIGUOUS_VALUE",
    "FILTER_LIMIT_EXCEEDED",
    "FILTER_SYNTAX_ERROR",
    "FILTER_TYPE_MISMATCH",
    "FILTER_UNKNOWN_DIALECT",
    "FILTER_UNKNOWN_FIELD",
    "FILTER_UNKNOWN_OPERATOR",
    "FILTER_UNKNOWN_VALUE",
    "And",
    "Call",
    "Compare",
    "FilterError",
    "FilterIssue",
    "FilterLimits",
    "FilterNode",
    "InList",
    "Not",
    "Or",
    "count_nodes",
    "depth_of",
]

# --- Stable error codes ----------------------------------------------------
#: The expression could not be tokenised/parsed (position points at the
#: offending character).
FILTER_SYNTAX_ERROR: Final = "FILTER_SYNTAX_ERROR"
#: The expression names a field that is not in the capability allow-list.
FILTER_UNKNOWN_FIELD: Final = "FILTER_UNKNOWN_FIELD"
#: The operator exists but the field's type does not support it.
FILTER_TYPE_MISMATCH: Final = "FILTER_TYPE_MISMATCH"
#: An allow-listed field is compared against a value of the wrong type, or a
#: workflow state is used on the lifecycle axis (e.g. ``status == "outdated"``).
FILTER_UNKNOWN_VALUE: Final = "FILTER_UNKNOWN_VALUE"
#: The value is a valid name but more than one row answers to it (two actors
#: sharing a display name). Refused rather than silently resolved to the first
#: match: picking one would answer 200 with rows the caller did not select.
FILTER_AMBIGUOUS_VALUE: Final = "FILTER_AMBIGUOUS_VALUE"
#: A function/operator outside the closed allow-list.
FILTER_UNKNOWN_OPERATOR: Final = "FILTER_UNKNOWN_OPERATOR"
#: A depth/term/length ceiling was exceeded.
FILTER_LIMIT_EXCEEDED: Final = "FILTER_LIMIT_EXCEEDED"
#: The caller asked for a dialect id that is not registered.
FILTER_UNKNOWN_DIALECT: Final = "FILTER_UNKNOWN_DIALECT"

#: Comparison operator spellings the neutral AST uses.
CompareOp = Literal["==", "!=", "<", "<=", ">", ">="]


@dataclass(frozen=True)
class FilterIssue:
    """One structured problem with a filter expression.

    Attributes:
        code: One of the ``FILTER_*`` constants above.
        message: Human-readable explanation (may name the field/operator).
        position: 0-based character offset in the submitted expression. For a
            missing token it points one past the end of the input.
        length: Optional span length; ``0`` when the position is a single
            character/EOF marker.
    """

    code: str
    message: str
    position: int
    length: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Return the wire form consumed by REST and the frontend builder."""
        return {
            "code": self.code,
            "message": self.message,
            "position": self.position,
            "length": self.length,
        }


class FilterError(Exception):
    """A rejected filter expression, carrying one or more :class:`FilterIssue`.

    Raised by dialects and by the compiler. The REST layer maps it to a
    structured HTTP 400 (never a 500); :meth:`code` returns the code of the
    first issue so a single-code client keeps working.
    """

    def __init__(self, issues: list[FilterIssue] | FilterIssue):
        if isinstance(issues, FilterIssue):
            issues = [issues]
        self.issues: list[FilterIssue] = list(issues)
        super().__init__(self.issues[0].message if self.issues else "Invalid filter")

    @property
    def code(self) -> str:
        """Code of the first issue (``FILTER_SYNTAX_ERROR`` when empty)."""
        return self.issues[0].code if self.issues else FILTER_SYNTAX_ERROR

    def to_dict(self) -> dict[str, Any]:
        """Return ``{"valid": False, "issues": [...]}`` for the validate route."""
        return {"valid": False, "issues": [issue.to_dict() for issue in self.issues]}


@dataclass(frozen=True)
class FilterLimits:
    """Server-side ceilings applied before any ORM path is derived.

    A filter is untrusted input: an expression of unbounded length/depth is a
    cheap denial-of-service vector even before it reaches the database, so the
    parser refuses it with :data:`FILTER_LIMIT_EXCEEDED`.
    """

    max_expression_length: int = 512
    max_depth: int = 8
    max_terms: int = 50

    def to_dict(self) -> dict[str, int]:
        return {
            "max_expression_length": self.max_expression_length,
            "max_depth": self.max_depth,
            "max_terms": self.max_terms,
        }


#: The one default limit set every dialect and endpoint uses.
DEFAULT_LIMITS: Final = FilterLimits()


# --- AST nodes -------------------------------------------------------------


@dataclass(frozen=True)
class And:
    left: FilterNode
    right: FilterNode
    position: int = 0


@dataclass(frozen=True)
class Or:
    left: FilterNode
    right: FilterNode
    position: int = 0


@dataclass(frozen=True)
class Not:
    operand: FilterNode
    position: int = 0


@dataclass(frozen=True)
class Compare:
    """``field <op> literal``."""

    field: str
    op: str
    value: Any
    position: int = 0


@dataclass(frozen=True)
class InList:
    """``field in [literal, ...]``."""

    field: str
    values: tuple[Any, ...]
    position: int = 0


@dataclass(frozen=True)
class Call:
    """An allow-listed string predicate, e.g. ``startsWith(title, "QS-")``."""

    name: str
    field: str
    args: tuple[Any, ...]
    position: int = 0


FilterNode = And | Or | Not | Compare | InList | Call


def count_nodes(node: FilterNode) -> int:
    """Return the number of nodes in *node* (a cheap term-count measure)."""
    if isinstance(node, (And, Or)):
        return 1 + count_nodes(node.left) + count_nodes(node.right)
    if isinstance(node, Not):
        return 1 + count_nodes(node.operand)
    return 1


def depth_of(node: FilterNode) -> int:
    """Return the nesting depth of *node* (leaves are depth 1)."""
    if isinstance(node, (And, Or)):
        return 1 + max(depth_of(node.left), depth_of(node.right))
    if isinstance(node, Not):
        return 1 + depth_of(node.operand)
    return 1
