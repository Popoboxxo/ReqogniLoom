"""
#2316 — LLM error codes are classified by an EXACT code -> exception map.

The four application sites that turn the ``llm_adapter`` router's structured
``{"error": {"code": ...}}`` dict back into a typed exception used to test the
code with ``"NOT_CONFIGURED" in code`` (or not classify at all). That substring
made ``BROKER_NOT_CONFIGURED`` (Celery/broker missing) indistinguishable from a
genuinely unconfigured provider, and it let a disabled capability
(``LLM_CAPABILITY_DISABLED``) collapse into an untyped ``ValueError``.

These tests pin the contract of :data:`application.base.LLM_ERROR_EXCEPTIONS`
and drive every call site with the real router-shaped error dict:

* ``BROKER_NOT_CONFIGURED`` -> generic path, NEVER ``LlmNotConfiguredError``
* ``LLM_NOT_CONFIGURED``   -> ``LlmNotConfiguredError``
* ``LLM_CAPABILITY_DISABLED`` -> ``LlmCapabilityDisabledError``
* an unknown code          -> generic path (no LLM classification)
"""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import pytest

from application.base import (
    LLM_ERROR_EXCEPTIONS,
    LlmNotConfiguredError,
    llm_error_for_code,
)
from application.requirement_service import RequirementService
from application.stakeholder_need_service import StakeholderNeedService
from llm_adapter.providers import (
    LLM_CAPABILITY_DISABLED,
    LLM_NOT_CONFIGURED,
    LlmCapabilityDisabledError,
)

pytestmark = pytest.mark.django_db

WS_ID = uuid.uuid4()
REQ_ID = uuid.uuid4()
NEED_ID = uuid.uuid4()

#: A broker error code that CONTAINS ``NOT_CONFIGURED`` — the exact string the
#: old substring heuristic misread as a provider-configuration failure.
BROKER_CODE = "BROKER_NOT_CONFIGURED"


def _ctx() -> MagicMock:
    ctx = MagicMock()
    ctx.tenant_id = uuid.uuid4()
    ctx.user_id = uuid.uuid4()
    ctx.active_roles = ("editor",)
    return ctx


def _error(code: str, message: str = "router said no") -> dict:
    return {"error": {"code": code, "message": message}}


# ---------------------------------------------------------------------------
# The mapping itself
# ---------------------------------------------------------------------------


def test_mapping_is_keyed_by_the_code_constants():
    """The map lists exactly the two codes that have a typed exception."""
    assert LLM_ERROR_EXCEPTIONS == {
        LLM_NOT_CONFIGURED: LlmNotConfiguredError,
        LLM_CAPABILITY_DISABLED: LlmCapabilityDisabledError,
    }


def test_broker_not_configured_is_not_an_llm_classification():
    """#2316: ``BROKER_NOT_CONFIGURED`` must not become LlmNotConfiguredError.

    This is the regression itself: the substring heuristic matched
    ``"NOT_CONFIGURED"`` inside the broker code and reported a broker outage as
    a missing LLM provider.
    """
    assert llm_error_for_code(BROKER_CODE, "no broker") is None
    assert not isinstance(llm_error_for_code(BROKER_CODE, "no broker"), LlmNotConfiguredError)


def test_llm_not_configured_still_maps_to_its_typed_exception():
    error = llm_error_for_code(LLM_NOT_CONFIGURED, "provider missing")
    assert isinstance(error, LlmNotConfiguredError)
    assert str(error) == "provider missing"


def test_capability_disabled_maps_to_its_typed_exception():
    error = llm_error_for_code(LLM_CAPABILITY_DISABLED, "gated off")
    assert isinstance(error, LlmCapabilityDisabledError)
    assert str(error) == "gated off"


def test_unknown_code_falls_through_to_no_classification():
    assert llm_error_for_code("LLM_PROVIDER_ERROR", "boom") is None
    assert llm_error_for_code("SOMETHING_ELSE", "boom") is None
    assert llm_error_for_code("", "boom") is None


# ---------------------------------------------------------------------------
# Site 1 — RequirementService._decompose_via_llm
# ---------------------------------------------------------------------------


def _decompose_with(code: str):
    with patch(
        "llm_adapter.services.decompose_requirement",
        return_value=_error(code),
    ):
        return RequirementService._decompose_via_llm(str(REQ_ID))


def test_decompose_broker_error_is_not_llm_not_configured():
    """The broker code stays on the generic ValueError path."""
    with pytest.raises(ValueError) as excinfo:
        _decompose_with(BROKER_CODE)

    assert type(excinfo.value) is ValueError
    assert not isinstance(excinfo.value, LlmNotConfiguredError)


def test_decompose_llm_not_configured_raises_typed_error():
    with pytest.raises(LlmNotConfiguredError):
        _decompose_with(LLM_NOT_CONFIGURED)


def test_decompose_capability_disabled_raises_capability_error():
    """#2316: was a bare ValueError -> MCP VALIDATION_ERROR (-32602)."""
    with pytest.raises(LlmCapabilityDisabledError):
        _decompose_with(LLM_CAPABILITY_DISABLED)


def test_decompose_unknown_code_is_generic():
    with pytest.raises(ValueError) as excinfo:
        _decompose_with("LLM_PROVIDER_ERROR")

    assert type(excinfo.value) is ValueError


# ---------------------------------------------------------------------------
# Site 2 — RequirementService.validate_requirement
# ---------------------------------------------------------------------------


def _validate_with(code: str):
    svc = RequirementService()
    with (
        patch("application.requirement_service.ServiceBase._set_tenant_context"),
        patch("application.requirement_service.Requirement.objects.filter") as mock_filter,
        patch("llm_adapter.services.validate_artifact", return_value=_error(code)),
    ):
        mock_filter.return_value.only.return_value.first.return_value = None
        return svc.validate_requirement(REQ_ID, _ctx())


def test_validate_broker_error_is_not_llm_not_configured():
    with pytest.raises(ValueError) as excinfo:
        _validate_with(BROKER_CODE)

    assert type(excinfo.value) is ValueError
    assert not isinstance(excinfo.value, LlmNotConfiguredError)


def test_validate_llm_not_configured_raises_typed_error():
    with pytest.raises(LlmNotConfiguredError):
        _validate_with(LLM_NOT_CONFIGURED)


def test_validate_capability_disabled_raises_capability_error():
    with pytest.raises(LlmCapabilityDisabledError):
        _validate_with(LLM_CAPABILITY_DISABLED)


# ---------------------------------------------------------------------------
# Site 3 — RequirementService.check_consistency
# ---------------------------------------------------------------------------


def _check_consistency_with(code: str):
    svc = RequirementService()
    with (
        patch("application.requirement_service.ServiceBase._set_tenant_context"),
        patch("workflow.services.outdated_item_ids", return_value=[]),
        patch("application.requirement_service.Requirement.objects.filter") as mock_filter,
        patch("llm_adapter.services.check_consistency", return_value=_error(code)),
    ):
        mock_filter.return_value.exclude.return_value.only.return_value = []
        return svc.check_consistency(WS_ID, _ctx())


def test_check_consistency_broker_error_is_not_llm_not_configured():
    with pytest.raises(ValueError) as excinfo:
        _check_consistency_with(BROKER_CODE)

    assert type(excinfo.value) is ValueError
    assert not isinstance(excinfo.value, LlmNotConfiguredError)


def test_check_consistency_llm_not_configured_raises_typed_error():
    with pytest.raises(LlmNotConfiguredError):
        _check_consistency_with(LLM_NOT_CONFIGURED)


def test_check_consistency_capability_disabled_raises_capability_error():
    """#2312 behaviour kept: the cap-disabled branch survives the mapping move."""
    with pytest.raises(LlmCapabilityDisabledError):
        _check_consistency_with(LLM_CAPABILITY_DISABLED)


# ---------------------------------------------------------------------------
# Site 4 — StakeholderNeedService.derive_requirements_async
# ---------------------------------------------------------------------------


def _derive_with(code: str):
    svc = StakeholderNeedService()
    with (
        patch("application.stakeholder_need_service.StakeholderNeed.objects.get"),
        patch("llm_adapter.services.derive_requirements", return_value=_error(code)),
    ):
        return svc.derive_requirements_async(_ctx(), NEED_ID)


def test_derive_broker_error_is_not_llm_not_configured():
    """Before #2316 EVERY code here was an untyped ValueError."""
    with pytest.raises(ValueError) as excinfo:
        _derive_with(BROKER_CODE)

    assert type(excinfo.value) is ValueError
    assert not isinstance(excinfo.value, LlmNotConfiguredError)


def test_derive_llm_not_configured_raises_typed_error():
    with pytest.raises(LlmNotConfiguredError):
        _derive_with(LLM_NOT_CONFIGURED)


def test_derive_capability_disabled_raises_capability_error():
    with pytest.raises(LlmCapabilityDisabledError):
        _derive_with(LLM_CAPABILITY_DISABLED)


def test_derive_unknown_code_is_generic():
    with pytest.raises(ValueError) as excinfo:
        _derive_with("LLM_PROVIDER_ERROR")

    assert type(excinfo.value) is ValueError
