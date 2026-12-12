"""Shared identifier-parsing primitives (AUD-015).

One UUID coercion contract for the whole backend. Before this module the same
five-line helper existed in at least nine modules with two incompatible error
contracts: some copies returned ``None`` on malformed input, others raised the
domain ``ValidationError``. A caller could not predict whether a broken id
produced a 400 or a silent ``None``.

The contract is now explicit at every call site:

* :func:`parse_uuid_or_none` - best-effort: a malformed value is ``None``.
* :func:`parse_uuid_or_raise` - strict: a malformed value raises
  :class:`~persistence.errors.ValidationError`, which the REST/MCP adapters
  already translate into their 400 / ``VALIDATION_ERROR`` envelope.

Both accept the value shapes the copies accepted (``UUID``, ``str``, ``None``)
and return a real ``UUID`` instance unchanged.
"""
from __future__ import annotations

from uuid import UUID

from persistence.errors import ValidationError

#: Exceptions raised while coercing a malformed value to ``UUID``.
#: ``AttributeError`` is included because the original copies caught it too:
#: ``str(value)`` on some objects can surface it.
_UUID_PARSE_ERRORS = (TypeError, ValueError, AttributeError)


def parse_uuid_or_none(value: object) -> UUID | None:
    """Return *value* as a :class:`~uuid.UUID`, or ``None`` when not UUID-shaped.

    ``None`` stays ``None`` (an absent id) and an already-parsed ``UUID`` is
    returned unchanged. Never raises: this is the lenient contract the
    best-effort call sites relied on.
    """
    if value is None or isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except _UUID_PARSE_ERRORS:
        return None


def parse_uuid_or_raise(
    value: object,
    *,
    field: str = "id",
    message: str | None = None,
    empty_is_none: bool = False,
) -> UUID | None:
    """Return *value* as a :class:`~uuid.UUID` (``None`` when absent) or raise.

    The strict counterpart of :func:`parse_uuid_or_none` for callers that must
    answer a 400 instead of degrading.

    Args:
        value: Raw value (``UUID``, ``str``, ``None``).
        field: Field name used in the default error message.
        message: Explicit error message; overrides the default so callers keep
            their historical wording byte-for-byte.
        empty_is_none: Treat ``""`` as an absent value (``None``) instead of a
            malformed one. Some call sites accepted an empty query parameter
            as "not supplied"; ``admin_ops.rest`` deliberately did not.

    Raises:
        ValidationError: *value* is neither absent nor UUID-shaped.
    """
    if value is None or (empty_is_none and value == ""):
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except _UUID_PARSE_ERRORS as exc:
        raise ValidationError(
            message or f"Field '{field}' is not a valid UUID: {value!r}"
        ) from exc


__all__ = ["parse_uuid_or_none", "parse_uuid_or_raise"]
