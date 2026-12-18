"""The resource-scope seam must fail closed when the setting is absent (#2518 H-189).

``scope_enforcement_enabled`` is the switch of the DEFAULT-DENY workspace
boundary (ADR-011/ADR-013). ``settings.AUTHZ_WORKSPACE_SCOPE_ENFORCED`` defaults
to ``True`` and the documentation describes ``false`` as an explicit rollback
window only -- but the accessor's own fallback was ``False``, so any context
where the setting is not defined (trimmed settings module, direct-call use)
silently disabled the boundary. The fallback is now ``True``.
"""
from __future__ import annotations

from django.conf import settings
from django.test import override_settings

from auth_tenancy.resource_scope import scope_enforcement_enabled


def test_defaults_to_enforced_when_the_setting_is_absent() -> None:
    with override_settings():
        del settings.AUTHZ_WORKSPACE_SCOPE_ENFORCED
        assert scope_enforcement_enabled() is True


@override_settings(AUTHZ_WORKSPACE_SCOPE_ENFORCED=False)
def test_explicit_rollback_window_is_still_honoured() -> None:
    assert scope_enforcement_enabled() is False


@override_settings(AUTHZ_WORKSPACE_SCOPE_ENFORCED=True)
def test_explicit_enforcement_is_honoured() -> None:
    assert scope_enforcement_enabled() is True
