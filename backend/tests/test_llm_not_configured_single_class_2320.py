"""#2320 — ``LlmNotConfiguredError`` has exactly ONE definition.

Before the fix there were two classes with the same name:

* ``llm_adapter.providers.LlmNotConfiguredError(Exception)`` — raised by every
  provider site and caught by ``llm_adapter.router``;
* ``application.base.LlmNotConfiguredError(RuntimeError)`` — raised by the
  application services through ``llm_error_for_code`` and caught by
  ``mcp_server.tools.requirements``. It carried **no** ``code`` attribute while
  the transports key off ``exc.code`` elsewhere in the tree.

Two classes with one name means an ``except`` clause bound to one import path
silently fails to catch an instance raised from the other. These tests pin the
identity of the single canonical class (``llm_adapter.errors``) and prove the
cross-path catch actually works, instead of asserting the names exist.
"""
from __future__ import annotations

import pytest


def test_application_base_reexports_the_canonical_class():
    """``application.base.LlmNotConfiguredError`` is the canonical object."""
    from application.base import LlmNotConfiguredError as application_copy
    from llm_adapter.errors import LlmNotConfiguredError as canonical

    assert application_copy is canonical


def test_application_services_facade_reexports_the_canonical_class():
    """``application.services`` (the ADR-01 facade) re-exports the same object."""
    from application.services import LlmNotConfiguredError as facade_copy
    from llm_adapter.errors import LlmNotConfiguredError as canonical

    assert facade_copy is canonical


def test_providers_module_reexports_the_canonical_class():
    """``llm_adapter.providers`` stays a working import surface for the class."""
    from llm_adapter.errors import LlmNotConfiguredError as canonical
    from llm_adapter.providers import LlmNotConfiguredError as providers_copy

    assert providers_copy is canonical


def test_no_second_class_with_the_same_name_survives():
    """Exactly one class object answers to the name in the three import paths."""
    from application.base import LlmNotConfiguredError as application_copy
    from application.services import LlmNotConfiguredError as facade_copy
    from llm_adapter.errors import LlmNotConfiguredError as canonical
    from llm_adapter.providers import LlmNotConfiguredError as providers_copy

    assert len(
        {id(application_copy), id(facade_copy), id(canonical), id(providers_copy)}
    ) == 1


def test_base_class_is_deliberately_exception_not_runtime_error():
    """The canonical base class is ``Exception`` (see ``llm_adapter.errors``).

    The ``RuntimeError`` base only ever existed on the duplicate
    ``application.base`` class and nothing depended on it; narrowing to
    ``Exception`` cannot make an existing ``except`` clause catch something new.
    This pins that decision so a future edit cannot silently widen the
    exception's blast radius.
    """
    from llm_adapter.errors import LlmNotConfiguredError

    assert issubclass(LlmNotConfiguredError, Exception)
    assert not issubclass(LlmNotConfiguredError, RuntimeError)


def test_except_clause_from_application_catches_a_provider_raised_instance():
    """``except`` imported from ``application.base`` catches a provider raise.

    ``get_provider`` raises the providers-side instance when no provider is
    configured. The clause is deliberately imported from the *other* path.
    """
    from application.base import LlmNotConfiguredError as application_copy
    from llm_adapter.providers import LLM_NOT_CONFIGURED, ProviderConfig, get_provider

    with pytest.raises(application_copy) as excinfo:
        get_provider(ProviderConfig(provider_name=""))

    assert excinfo.value.code == LLM_NOT_CONFIGURED


def test_except_clause_from_providers_catches_an_application_raised_instance():
    """``except`` imported from ``llm_adapter.providers`` catches a service raise.

    ``llm_error_for_code`` is the application-side factory the services use to
    turn the router's structured error dict back into a typed exception.
    """
    from application.base import llm_error_for_code
    from llm_adapter.providers import LLM_NOT_CONFIGURED, LlmNotConfiguredError

    error = llm_error_for_code(LLM_NOT_CONFIGURED, "no provider configured")
    assert error is not None
    assert isinstance(error, LlmNotConfiguredError)
    assert error.code == LLM_NOT_CONFIGURED
