"""Request-scoped REST warning envelope (SPEC-reaction-rules 6.4, AC-18).

Reaction-rule warnings are collected in a ContextVar while a write runs. This
middleware is the single REST transport owner of that bucket, independent of
whether the request reached a ViewSet (``BaseEntityViewSet``) or a plain
``APIView`` (bulk update/transition, release, decompose commit, suggestion
accept, interview formalize, ...):

* ``__call__`` clears the bucket before every request and drops whatever was
  left over after the response — a long-lived worker thread can never carry a
  stale warning into a later request.
* ``process_template_response`` runs before DRF renders ``Response.data`` and
  adds the additive top-level ``warnings`` key to 2xx ``dict`` responses for
  write methods (POST/PUT/PATCH), only when the list is non-empty.

Mirrors ``memory.middleware.MemoryInjectionLedgerMiddleware``: non-DRF
responses have no ``.data`` and stay byte-identical; GET responses and error
responses never receive the key.
"""
from __future__ import annotations

from typing import Any, Callable

from application.reaction_rules.envelope import (
    attach_warnings,
    clear_warnings,
    take_warnings,
)

#: HTTP methods whose 2xx dict response carries the write-only warning key.
_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH"})


class WriteWarningEnvelopeMiddleware:
    """Attach reaction-rule warnings to 2xx dict responses of write requests."""

    def __init__(self, get_response: Callable[[Any], Any]) -> None:
        self.get_response = get_response

    def __call__(self, request: Any) -> Any:
        # A fresh bucket per request; a previous request's leftover must never
        # leak into this one.
        clear_warnings()
        try:
            return self.get_response(request)
        finally:
            # process_template_response normally consumes the bucket; this
            # backstop covers non-DRF responses, early short-circuits and
            # exceptions (no request may leave warnings behind).
            take_warnings()

    def process_template_response(self, request: Any, response: Any) -> Any:
        warnings = take_warnings()
        if not warnings:
            return response
        if request.method not in _WRITE_METHODS:
            return response
        status_code = getattr(response, "status_code", None)
        if not isinstance(status_code, int) or not 200 <= status_code < 300:
            return response
        data = getattr(response, "data", None)
        if not isinstance(data, dict):
            return response
        attach_warnings(data, warnings)
        return response


__all__ = ["WriteWarningEnvelopeMiddleware"]
