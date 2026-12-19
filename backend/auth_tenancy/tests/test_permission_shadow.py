"""H-11 regression tests for the shadow-verify comparator.

In ``authoritative`` mode the NEW permission model governs, so an internal
error on the comparison path must fail CLOSED (deny) instead of returning the
legacy verdict, which may still be an allow. In ``shadow`` mode the legacy
verdict keeps deciding and is returned unchanged on error.
"""
from __future__ import annotations

from uuid import uuid4

import pytest

from auth_tenancy.context import AuthContext, AuthMethod
from auth_tenancy.models import GlobalPermissionDefinition
from auth_tenancy.services import permission_shadow
from persistence.models import Tenant


def _ctx(tenant: Tenant) -> AuthContext:
    return AuthContext(
        user_id=uuid4(),
        tenant_id=tenant.id,
        active_roles=("admin",),
        auth_method=AuthMethod.BEARER_TOKEN,
    )


def _definition(tenant: Tenant, mode: str) -> GlobalPermissionDefinition:
    return GlobalPermissionDefinition.unscoped.create(
        tenant_id=tenant.id,
        permission_json={},
        enforcement_mode=mode,
    )


def _explode(*args, **kwargs):
    raise RuntimeError("matrix evaluation failed")


@pytest.mark.django_db
def test_authoritative_mode_error_denies_instead_of_falling_back(
    monkeypatch,
) -> None:
    """H-11: an authoritative tenant must not inherit a legacy allow."""
    tenant = Tenant.objects.create(name="PS-Auth", slug="ps-auth")
    _definition(tenant, GlobalPermissionDefinition.ENFORCEMENT_AUTHORITATIVE)
    monkeypatch.setattr(permission_shadow, "evaluate_matrix", _explode)

    verdict = permission_shadow.shadow_decide(
        legacy_decision=True,
        ctx=_ctx(tenant),
        operation="requirement.read",
    )

    assert verdict is False


@pytest.mark.django_db
def test_shadow_mode_error_keeps_the_legacy_verdict(monkeypatch) -> None:
    """Documented invariant: in shadow mode nothing changes on error."""
    tenant = Tenant.objects.create(name="PS-Shadow", slug="ps-shadow")
    _definition(tenant, GlobalPermissionDefinition.ENFORCEMENT_SHADOW)
    monkeypatch.setattr(permission_shadow, "evaluate_matrix", _explode)

    ctx = _ctx(tenant)
    assert (
        permission_shadow.shadow_decide(
            legacy_decision=True, ctx=ctx, operation="requirement.read"
        )
        is True
    )
    assert (
        permission_shadow.shadow_decide(
            legacy_decision=False, ctx=ctx, operation="requirement.read"
        )
        is False
    )
