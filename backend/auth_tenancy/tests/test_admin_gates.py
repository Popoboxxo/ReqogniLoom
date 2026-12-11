"""Allowed/denied matrix for the canonical admin gates (AUD-013).

Each variant gets its own matrix, so the three meanings can never silently
collapse back into two same-named helpers:

* ``is_tenant_admin``           — strict: active tenant-wide ``TenantRole(admin)``.
* ``is_admin_or_tenant_admin``  — loose: ``admin`` RBAC role OR tenant-admin.
* ``is_django_superuser``       — deployment-level ``User.is_superuser``.

The central assertion is the one the audit finding named: the SAME context
passes the loose variant and fails the strict one, which is exactly why the
old same-named ``_is_system_admin`` copies granted different access per file.
"""
from __future__ import annotations

import pytest
from django.utils import timezone

from auth_tenancy.admin_gates import (
    is_admin_or_tenant_admin,
    is_django_superuser,
    is_tenant_admin,
)
from auth_tenancy.context import AuthContext, AuthMethod
from auth_tenancy.models import ROLE_ADMIN, ROLE_EDITOR, TenantRole
from auth_tenancy.tests.conftest import active_tenant
from persistence.models import User


def _ctx(user: User, tenant, roles: tuple[str, ...] = ()) -> AuthContext:
    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=roles,
        auth_method=AuthMethod.BEARER_TOKEN,
    )


# ---------------------------------------------------------------------------
# is_tenant_admin (strict)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestIsTenantAdmin:
    def test_true_for_active_tenant_admin(self, tenant_a, user_a):
        with active_tenant(tenant_a):
            TenantRole.objects.create(
                tenant=tenant_a, user=user_a, role=TenantRole.ROLE_ADMIN
            )
            assert is_tenant_admin(_ctx(user_a, tenant_a)) is True

    def test_false_for_workspace_admin_role_without_tenant_role(self, tenant_a, user_a):
        """The distinction the audit finding is about: ``has_role("admin")``
        is a workspace role, not System-Admin."""
        with active_tenant(tenant_a):
            assert is_tenant_admin(_ctx(user_a, tenant_a, roles=(ROLE_ADMIN,))) is False

    def test_false_for_plain_editor(self, tenant_a, user_a):
        with active_tenant(tenant_a):
            assert is_tenant_admin(_ctx(user_a, tenant_a, roles=(ROLE_EDITOR,))) is False

    def test_false_for_suspended_tenant_admin(self, tenant_a, user_a):
        with active_tenant(tenant_a):
            TenantRole.objects.create(
                tenant=tenant_a,
                user=user_a,
                role=TenantRole.ROLE_ADMIN,
                suspended_at=timezone.now(),
            )
            assert is_tenant_admin(_ctx(user_a, tenant_a)) is False

    def test_false_for_deactivated_user(self, tenant_a, user_a):
        """Mirrors AuthorizationService.is_tenant_admin's ``user__is_active``
        filter: a deactivated admin's leftover role row grants nothing."""
        with active_tenant(tenant_a):
            TenantRole.objects.create(
                tenant=tenant_a, user=user_a, role=TenantRole.ROLE_ADMIN
            )
            user_a.is_active = False
            user_a.save(update_fields=["is_active"])
            assert is_tenant_admin(_ctx(user_a, tenant_a)) is False

    def test_false_for_tenant_admin_of_another_tenant(self, tenant_a, tenant_b, user_a):
        with active_tenant(tenant_b):
            TenantRole.objects.create(
                tenant=tenant_b, user=user_a, role=TenantRole.ROLE_ADMIN
            )
        with active_tenant(tenant_a):
            assert is_tenant_admin(_ctx(user_a, tenant_a)) is False

    def test_lookup_error_denies(self, monkeypatch, tenant_a, user_a):
        class _Boom:
            def __init__(self, *args, **kwargs):
                raise RuntimeError("authorization backend down")

        monkeypatch.setattr("auth_tenancy.services.AuthorizationService", _Boom)
        with active_tenant(tenant_a):
            assert is_tenant_admin(_ctx(user_a, tenant_a)) is False


# ---------------------------------------------------------------------------
# is_admin_or_tenant_admin (loose)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestIsAdminOrTenantAdmin:
    def test_true_for_admin_role_without_tenant_role(self, tenant_a, user_a):
        with active_tenant(tenant_a):
            assert (
                is_admin_or_tenant_admin(_ctx(user_a, tenant_a, roles=(ROLE_ADMIN,)))
                is True
            )

    def test_true_for_tenant_admin_without_roles(self, tenant_a, user_a):
        with active_tenant(tenant_a):
            TenantRole.objects.create(
                tenant=tenant_a, user=user_a, role=TenantRole.ROLE_ADMIN
            )
            assert is_admin_or_tenant_admin(_ctx(user_a, tenant_a)) is True

    def test_true_for_both(self, tenant_a, user_a):
        with active_tenant(tenant_a):
            TenantRole.objects.create(
                tenant=tenant_a, user=user_a, role=TenantRole.ROLE_ADMIN
            )
            assert (
                is_admin_or_tenant_admin(_ctx(user_a, tenant_a, roles=(ROLE_ADMIN,)))
                is True
            )

    def test_false_for_plain_editor(self, tenant_a, user_a):
        with active_tenant(tenant_a):
            assert (
                is_admin_or_tenant_admin(_ctx(user_a, tenant_a, roles=(ROLE_EDITOR,)))
                is False
            )

    def test_false_for_no_roles(self, tenant_a, user_a):
        with active_tenant(tenant_a):
            assert is_admin_or_tenant_admin(_ctx(user_a, tenant_a)) is False

    def test_is_a_strict_superset_of_is_tenant_admin(self, tenant_a, user_a):
        """Every tenant-admin passes the loose variant too."""
        with active_tenant(tenant_a):
            TenantRole.objects.create(
                tenant=tenant_a, user=user_a, role=TenantRole.ROLE_ADMIN
            )
            tenant_admin_ctx = _ctx(user_a, tenant_a)
            assert is_tenant_admin(tenant_admin_ctx) is True
            assert is_admin_or_tenant_admin(tenant_admin_ctx) is True

    def test_workspace_admin_passes_only_the_loose_variant(self, tenant_a, user_a):
        """The AUD-013 divergence, stated once: same caller, two answers."""
        with active_tenant(tenant_a):
            workspace_admin_ctx = _ctx(user_a, tenant_a, roles=(ROLE_ADMIN,))
            assert is_tenant_admin(workspace_admin_ctx) is False
            assert is_admin_or_tenant_admin(workspace_admin_ctx) is True


# ---------------------------------------------------------------------------
# is_django_superuser (deployment-level)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestIsDjangoSuperuser:
    def test_true_for_superuser(self, tenant_a):
        user = User.objects.create(
            username="gate-super",
            email="gate-super@a.test",
            tenant=tenant_a,
            is_staff=True,
            is_superuser=True,
        )
        assert is_django_superuser(user.id) is True

    def test_false_for_ordinary_user(self, user_a):
        assert is_django_superuser(user_a.id) is False

    def test_false_for_tenant_admin_without_superuser_flag(self, tenant_a, user_a):
        with active_tenant(tenant_a):
            TenantRole.objects.create(
                tenant=tenant_a, user=user_a, role=TenantRole.ROLE_ADMIN
            )
            assert is_django_superuser(user_a.id) is False

    def test_false_for_unknown_user_id(self):
        from uuid import uuid4

        assert is_django_superuser(uuid4()) is False

    def test_lookup_error_denies(self, monkeypatch):
        from uuid import uuid4

        class _FailingManager:
            def filter(self, *args, **kwargs):
                raise RuntimeError("database down")

        monkeypatch.setattr(User, "objects", _FailingManager())
        assert is_django_superuser(uuid4()) is False
