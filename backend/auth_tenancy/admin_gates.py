"""Canonical admin gates for the ``/admin/*`` and ``/system/*`` REST surfaces.

Before this module the same two helper *names* carried different meanings in
several adapters (audit finding AUD-013):

* ``_is_system_admin`` was ``ctx.has_role("admin") or is_tenant_admin(...)``
  (the LOOSE form) in ``admin_ops.theme_rest`` and ``admin_ops.rate_limit_rest``,
  but tenant-admin-only (the STRICT form) in
  ``admin_ops.artifact_vector_rest`` and ``memory.memory_rest``.
* ``_is_superuser`` was duplicated byte-identically in
  ``admin_ops.artifact_vector_rest``, ``admin_ops.embedding_rest`` and
  ``memory.memory_rest``.

Same name, different access decision: a caller who is merely admin of one
workspace passed the theme/rate-limit gate and was denied the vector/memory
gate. The strict memory form was introduced deliberately after a review
because the loose form was too broad, so the divergence was a real bug class,
not style.

The three questions are now stated explicitly, and every adapter imports the
variant whose MEANING its endpoint documents:

:func:`is_tenant_admin`
    System-Admin: the caller holds an active tenant-wide
    ``TenantRole(admin)``. A merely workspace-scoped ``admin`` role does NOT
    pass. Use this where the endpoint governs tenant- or deployment-wide
    state that a single workspace's admin must not reach.

:func:`is_admin_or_tenant_admin`
    The ``admin`` RBAC role *or* tenant-admin. On a URL with no workspace in
    scope ``ctx.has_role("admin")`` resolves from the tenant-wide UNION of the
    caller's workspace roles, so this is the LOOSE variant. Use it only where
    that breadth is the documented policy of the endpoint.

:func:`is_django_superuser`
    Deployment-level identity (``User.is_superuser``), for writes to
    process-global rows shared by every tenant.

All three are predicates returning ``bool`` (the style the codebase already
uses) and fail closed: any lookup error denies.
"""
from __future__ import annotations

from typing import Any

from .context import AuthContext
from .models import ROLE_ADMIN
from .resource_scope import _is_tenant_admin

__all__ = [
    "is_admin_or_tenant_admin",
    "is_django_superuser",
    "is_tenant_admin",
]


def is_tenant_admin(ctx: AuthContext) -> bool:
    """Return whether *ctx* holds an active tenant-admin (System-Admin) role.

    Thin public delegate to the canonical
    :func:`auth_tenancy.resource_scope._is_tenant_admin` (the same check the
    permission seam uses), so there is exactly one implementation. Fail-closed:
    a lookup error denies.

    Use this instead of a ``ctx.has_role("admin")`` check wherever the route
    governs tenant- or deployment-wide state: on a URL with no ``workspace_id``
    in scope ``has_role("admin")`` resolves from the tenant-wide UNION of the
    caller's workspace roles, so a caller who is merely admin of ONE workspace
    would otherwise read or change another tenant's/workspace's configuration.
    """
    return _is_tenant_admin(ctx)


def is_admin_or_tenant_admin(ctx: AuthContext) -> bool:
    """Return whether *ctx* holds the ``admin`` RBAC role OR tenant-admin.

    The ``admin`` role is workspace-level. Endpoints that call this carry no
    ``workspace_id``, so ``active_roles`` is the tenant-wide union of the
    caller's workspace roles and a workspace-scoped admin passes. That is the
    documented policy of the theme and rate-limit admin routes (which mirror
    the banner route), NOT of the vector/memory settings routes.
    """
    return ctx.has_role(ROLE_ADMIN) or is_tenant_admin(ctx)


def is_django_superuser(user_id: Any) -> bool:
    """Return whether *user_id* belongs to a Django superuser.

    Deployment-level write gate for process-global settings rows shared by
    every tenant (artifact-vector settings, embedding-column DDL, memory
    settings). Deliberately stricter than any tenant/workspace role.

    Mirrors the previous local copies exactly (a single ``User`` lookup plus
    the ``is_superuser`` flag); a lookup failure denies.
    """
    from persistence.models import User

    try:
        user = User.objects.filter(id=user_id).first()
    except Exception:  # noqa: BLE001 - a lookup failure must never grant access
        return False
    return bool(user and user.is_superuser)
