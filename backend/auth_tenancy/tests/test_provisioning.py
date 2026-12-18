"""
ARCH-L1-011 AuthAndTenancy — provision_admin tenant-role provisioning tests.

Covers that provision_admin (used by the mandatory bootstrap_admin management
command) also creates the tenant's first TenantRole(admin), not just the
workspace-level UserRole(admin), and does so idempotently.
"""
from __future__ import annotations

import pytest

from auth_tenancy.models import TenantRole
from auth_tenancy.provisioning import ProvisioningError, provision_admin
from persistence.models import Tenant, User
from persistence.tenancy import TenantContext


@pytest.mark.django_db
def test_provision_admin_creates_first_tenant_admin_role():
    result = provision_admin(
        username="bootstrap-test-admin",
        email="bootstrap-test@demo.local",
        password="a-real-password-123",
    )
    assert result.tenant_role.user_id == result.user.id
    assert result.tenant_role.tenant_id == result.tenant.id
    assert result.tenant_role.role == TenantRole.ROLE_ADMIN
    assert TenantRole.unscoped.filter(
        tenant_id=result.tenant.id, user_id=result.user.id, role=TenantRole.ROLE_ADMIN
    ).exists()


@pytest.mark.django_db
def test_provision_admin_is_idempotent_for_tenant_role_too():
    first = provision_admin(
        username="bootstrap-test-admin2",
        email="bootstrap-test2@demo.local",
        password="a-real-password-123",
    )
    second = provision_admin(
        username="bootstrap-test-admin2",
        email="bootstrap-test2@demo.local",
        password="unused-on-second-call",
    )
    assert TenantRole.unscoped.filter(
        tenant_id=first.tenant.id, user_id=first.user.id, role=TenantRole.ROLE_ADMIN
    ).count() == 1
    assert second.tenant_role.id == first.tenant_role.id


@pytest.mark.django_db
def test_provision_admin_restores_the_callers_tenant_context():
    """H-187: provisioning must not clear a tenant context it did not open."""
    caller_tenant = Tenant.objects.create(name="caller", slug="caller-tenant")
    TenantContext.set_tenant(caller_tenant.id)
    try:
        provision_admin(
            username="bootstrap-test-admin3",
            email="bootstrap-test3@demo.local",
            password="a-real-password-123",
        )
        assert TenantContext.is_set()
        assert TenantContext.get_tenant() == caller_tenant.id
    finally:
        TenantContext.clear_tenant()


@pytest.mark.django_db
def test_provision_admin_does_not_leave_a_superuser_without_a_password():
    """H-188: a rejected password must not leave a persisted superuser behind."""
    with pytest.raises(ProvisioningError):
        provision_admin(
            username="bootstrap-test-admin4",
            email="bootstrap-test4@demo.local",
            password=None,
        )
    assert not User.objects.filter(username="bootstrap-test-admin4").exists()
