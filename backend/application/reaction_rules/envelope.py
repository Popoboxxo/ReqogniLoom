"""Write-response warning envelope (SPEC-reaction-rules 6.4, AC-18).

Rule warnings are produced deep inside a write (``application/reaction_rules``)
and answered by the transport that started it (REST response, MCP ``ToolResult``).
This module is the per-request bucket between the two:

* :func:`record_warnings` is called by the runner and the transition hook.
* :func:`clear_warnings` is called when a transport starts a write request/tool call.
* :func:`take_warnings` returns and clears the bucket so the transport can add the
  additive top-level ``warnings`` key — only when the list is non-empty.

No imports from the engine or ORM here: this module is loaded by ``writes``
(which must stay free of engine imports) and by the transport layers.
"""
from __future__ import annotations

from collections.abc import Iterable
from contextvars import ContextVar
from typing import Any

#: Rule warnings collected during the current request / tool call.
_collected: ContextVar[list[Any] | None] = ContextVar(
    "reaction_rule_warnings", default=None
)


def clear_warnings() -> None:
    """Start a fresh warning bucket (called at the beginning of a write request)."""
    _collected.set([])


def record_warnings(warnings: Iterable[Any]) -> None:
    """Append *warnings* (``RuleWarning`` objects) to the current bucket."""
    items = list(warnings)
    if not items:
        return
    bucket = _collected.get()
    if bucket is None:
        bucket = []
        _collected.set(bucket)
    bucket.extend(items)


def take_warnings() -> list[Any]:
    """Return the collected warnings and clear the bucket."""
    bucket = _collected.get() or []
    _collected.set([])
    return list(bucket)


def warning_payload(warnings: Iterable[Any]) -> list[dict[str, Any]]:
    """The cardinality of one :class:`RuleWarning` on the wire."""
    return [
        {"code": w.code, "detail": w.detail, "rule": w.rule}
        for w in warnings
    ]


def attach_warnings(payload: dict[str, Any], warnings: Iterable[Any]) -> None:
    """Add the additive ``warnings`` key to *payload* (no-op when empty)."""
    items = warning_payload(warnings)
    if not items:
        return
    existing = payload.get("warnings")
    if isinstance(existing, list):
        payload["warnings"] = [*existing, *items]
    else:
        payload["warnings"] = items


__all__ = [
    "attach_warnings",
    "clear_warnings",
    "record_warnings",
    "take_warnings",
    "warning_payload",
]
