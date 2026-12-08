"""LLM error types shared by every layer (issue #2320).

Why this module exists
----------------------
``LlmNotConfiguredError`` used to be defined **twice**:
``llm_adapter.providers`` (raised by the provider implementations, caught by
``llm_adapter.router``) and ``application.base`` (raised by the application
services through ``llm_error_for_code``, caught by
``mcp_server.tools.requirements``). Two classes with one name meant an
``except`` clause bound to one path could not catch an instance raised from the
other, and only the providers' copy carried the ``code`` attribute a transport
keys off — so the application-side instance would have raised
``AttributeError`` on ``exc.code``.

This module holds the single definition. It is deliberately dependency-free —
no Django, no redis, no provider SDK — so layer 2 (``application``) and layer 3
(``mcp_server``) can import the class without importing a provider
implementation.

``llm_adapter.providers`` re-exports these names unchanged, so every existing
``from llm_adapter.providers import LlmNotConfiguredError`` keeps working.

Why the base class is :class:`Exception`, not :class:`RuntimeError`
------------------------------------------------------------------
* The ``RuntimeError`` base existed only on the duplicate
  ``application.base`` class, and nothing depended on it: the suite contains no
  ``issubclass``/``isinstance`` assertion on it, and the only ``except
  RuntimeError`` clauses in ``backend/`` (``mcp_server.tools.base`` and
  ``mcp_server.tools.generic`` schema helpers, ``se_metrics.cache``) are not on
  a path an LLM error can reach.
* Narrowing ``RuntimeError`` -> ``Exception`` is the safe direction: a
  pre-existing ``except`` clause cannot start catching something it did not
  catch before. Widening would have that risk.
* It keeps the class consistent with its siblings in the same family
  (:class:`LlmProviderUnknownError`, :class:`LlmCapabilityDisabledError`),
  which are plain ``Exception``. One of three being different is exactly the
  inconsistency that produced the duplicate in the first place.
"""
from __future__ import annotations

__all__ = [
    "LLM_CAPABILITY_DISABLED",
    "LLM_NOT_CONFIGURED",
    "LlmCapabilityDisabledError",
    "LlmNotConfiguredError",
]

#: No LLM provider is configured (or an unknown one is named).
LLM_NOT_CONFIGURED = "LLM_NOT_CONFIGURED"

#: Error code returned when the caller requests a capability that is gated off
#: by ``LLM_CAPABILITIES`` (#1148). Deliberately distinct from
#: ``LLM_NOT_CONFIGURED`` (which means "no/unknown provider is configured"):
#: a disabled capability is an intentional deployment choice, but clients were
#: treating it as a setup error because both cases returned the same code.
#: Lives here, next to its typed exception, so the code and the error class
#: have exactly one definition (#2312, #2320).
LLM_CAPABILITY_DISABLED = "LLM_CAPABILITY_DISABLED"


class LlmNotConfiguredError(Exception):
    """Raised when no LLM provider is configured (code: ``LLM_NOT_CONFIGURED``)."""

    code: str = LLM_NOT_CONFIGURED


class LlmCapabilityDisabledError(Exception):
    """Raised when a capability is gated off by ``LLM_CAPABILITIES``.

    Carries the ``LLM_CAPABILITY_DISABLED`` code (#1148) so a boundary that is
    handed the router's structured error can re-raise it as a typed refusal
    instead of an anonymous string, and a transport can answer with the
    registered ``-32012`` JSON-RPC code rather than ``INTERNAL_ERROR`` (#2312).
    """

    code: str = LLM_CAPABILITY_DISABLED
