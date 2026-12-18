"""
COMP-AT-002 AuthorizationService — tests.

Covers REQ-L3-AT002-001 (RBAC allow/deny per role), REQ-L3-AT002-002 (Approver
preset restriction + suspension) and REQ-L3-AT002-003 (admin-guarded assignment).
"""
from __future__ import annotations

import pytest

from auth_tenancy.errors import PermissionDenied
from auth_tenancy.models import (
    ROLE_ADMIN,
    ROLE_APPROVER,
    ROLE_EDITOR,
    ROLE_VIEWER,
    UserRole,
)
from auth_tenancy.services.authorization import (
    AuthorizationService,
    Operation,
    PresetPolicyValidator,
    is_django_superuser,
)
from persistence.models import User, Workspace

from .conftest import active_tenant

# -- REQ-L3-AT002-001 RBAC matrix -----------------------------------------


def test_viewer_can_read_but_not_write():
    svc = AuthorizationService()
    assert svc.decide_access((ROLE_VIEWER,), Operation.READ).allow is True
    assert svc.decide_access((ROLE_VIEWER,), Operation.WRITE).allow is False


def test_editor_cannot_approve():
    svc = AuthorizationService()
    assert svc.decide_access((ROLE_EDITOR,), Operation.WRITE).allow is True
    assert (
        svc.decide_access((ROLE_EDITOR,), Operation.WORKFLOW_APPROVAL).allow is False
    )


def test_approver_can_approve():
    svc = AuthorizationService()
    assert (
        svc.decide_access((ROLE_APPROVER,), Operation.WORKFLOW_APPROVAL).allow is True
    )


def test_admin_can_do_everything():
    svc = AuthorizationService()
    for op in Operation:
        assert svc.decide_access((ROLE_ADMIN,), op).allow is True


def test_enforce_raises_permission_denied_for_viewer_write():
    svc = AuthorizationService()
    with pytest.raises(PermissionDenied) as exc:
        svc.enforce((ROLE_VIEWER,), Operation.WRITE)
    assert exc.value.code == "insufficient_permissions"
    assert exc.value.status_code == 403


def test_no_roles_denies_everything():
    svc = AuthorizationService()
    assert svc.decide_access((), Operation.READ).allow is False


# -- is_django_superuser: deployment-level identity probe -------------------


@pytest.mark.django_db
def test_is_django_superuser_true_only_for_superuser(tenant_a, user_a):
    with active_tenant(tenant_a):
        assert is_django_superuser(user_a.id) is False
        user_a.is_superuser = True
        user_a.save(update_fields=["is_superuser"])
        assert is_django_superuser(user_a.id) is True


@pytest.mark.django_db
def test_is_django_superuser_fails_closed_for_unknown_id():
    from uuid import uuid4

    assert is_django_superuser(uuid4()) is False


def test_is_django_superuser_fails_closed_when_lookup_raises(monkeypatch):
    """A DB outage must answer False, never grant the deployment-level write."""
    from uuid import uuid4

    from persistence.models import User

    class _BrokenManager:
        def filter(self, *args, **kwargs):
            raise RuntimeError("database unavailable")

    monkeypatch.setattr(User, "objects", _BrokenManager())
    assert is_django_superuser(uuid4()) is False


# -- REQ-L3-AT002-002 Approver preset restriction -------------------------


def test_approver_only_allowed_in_extended_preset():
    assert PresetPolicyValidator.is_role_allowed_in_preset(ROLE_APPROVER, "extended")
    assert not PresetPolicyValidator.is_role_allowed_in_preset(ROLE_APPROVER, "standard")
    assert not PresetPolicyValidator.is_role_allowed_in_preset(ROLE_APPROVER, "minimal")


def test_non_approver_roles_allowed_in_any_preset():
    for preset in ("minimal", "standard", "extended"):
        assert PresetPolicyValidator.is_role_allowed_in_preset(ROLE_EDITOR, preset)


@pytest.mark.django_db
def test_assign_approver_in_standard_preset_fails(tenant_a, user_a):
    """Fix round 2 (N-3): ``assign_role`` now resolves the Approver gate's
    tier from a fresh, uncached DB read (see
    ``AuthorizationService._uncached_approver_gate_tier``) rather than
    trusting the caller-supplied ``preset`` kwarg — a caller-supplied value
    is no longer authoritative for this decision (that was precisely the
    class of staleness/spoofing risk the fix closes). This test therefore
    creates a workspace whose REAL preset is ``"standard"`` and asserts the
    rejection follows the real state, independent of whatever ``preset``
    string is passed in.
    """
    svc = AuthorizationService()
    with active_tenant(tenant_a):
        workspace_standard = Workspace.objects.create(
            tenant=tenant_a, name="WS-A-STD", preset={"name": "standard"}
        )
        with pytest.raises(ValueError):
            svc.assign_role(
                actor_roles=(ROLE_ADMIN,),
                actor_is_tenant_admin=False,
                target_user_id=user_a.id,
                workspace_id=workspace_standard.id,
                tenant_id=tenant_a.id,
                role=ROLE_APPROVER,
                preset="extended",  # deliberately spoofed; must be ignored
                assigned_by_user_id=user_a.id,
                target_is_member=True,
            )


@pytest.mark.django_db
def test_assign_approver_in_extended_preset_ok(tenant_a, user_a, workspace_a):
    svc = AuthorizationService()
    with active_tenant(tenant_a):
        ur = svc.assign_role(
            actor_roles=(ROLE_ADMIN,),
            actor_is_tenant_admin=False,
            target_user_id=user_a.id,
            workspace_id=workspace_a.id,
            tenant_id=tenant_a.id,
            role=ROLE_APPROVER,
            preset="extended",
            assigned_by_user_id=user_a.id,
            target_is_member=True,
        )
        assert ur.role == ROLE_APPROVER
        assert ur.is_active


@pytest.mark.django_db
def test_preset_downgrade_suspends_approver(tenant_a, user_a, workspace_a):
    svc = AuthorizationService()
    with active_tenant(tenant_a):
        svc.assign_role(
            actor_roles=(ROLE_ADMIN,),
            actor_is_tenant_admin=False,
            target_user_id=user_a.id,
            workspace_id=workspace_a.id,
            tenant_id=tenant_a.id,
            role=ROLE_APPROVER,
            preset="extended",
            assigned_by_user_id=user_a.id,
            target_is_member=True,
        )
        suspended = svc.suspend_approver_assignments(workspace_id=workspace_a.id)
        assert suspended == 1
        roles = svc.active_roles_for(user_id=user_a.id, workspace_id=workspace_a.id)
        assert ROLE_APPROVER not in roles


# -- REQ-L3-AT002-003 admin guard -----------------------------------------


@pytest.mark.django_db
def test_non_admin_cannot_assign_role(tenant_a, user_a, workspace_a):
    svc = AuthorizationService()
    with active_tenant(tenant_a), pytest.raises(PermissionDenied):
        svc.assign_role(
            actor_roles=(ROLE_EDITOR,),
            actor_is_tenant_admin=False,
            target_user_id=user_a.id,
            workspace_id=workspace_a.id,
            tenant_id=tenant_a.id,
            role=ROLE_EDITOR,
            preset="extended",
            assigned_by_user_id=user_a.id,
            target_is_member=True,
        )


@pytest.mark.django_db
def test_non_member_target_onboarded_by_admin(tenant_a, user_a, workspace_a):
    """SEC-05: assigning a role to a non-member is onboarding, not an error."""
    svc = AuthorizationService()
    with active_tenant(tenant_a):
        ur = svc.assign_role(
            actor_roles=(ROLE_ADMIN,),
            actor_is_tenant_admin=False,
            target_user_id=user_a.id,
            workspace_id=workspace_a.id,
            tenant_id=tenant_a.id,
            role=ROLE_EDITOR,
            preset="extended",
            assigned_by_user_id=user_a.id,
            target_is_member=False,
        )
        assert ur.role == ROLE_EDITOR
        assert UserRole.objects.filter(
            user_id=user_a.id, workspace_id=workspace_a.id, role=ROLE_EDITOR
        ).exists()


@pytest.mark.django_db
def test_first_admin_bootstrap_self_assignment_allowed(tenant_a, user_a, workspace_a):
    """SEC-05: a caller with no admin role anywhere may self-assign admin
    when the workspace currently has zero active admin holders."""
    svc = AuthorizationService()
    with active_tenant(tenant_a):
        ur = svc.assign_role(
            actor_roles=(),
            actor_is_tenant_admin=False,
            target_user_id=user_a.id,
            workspace_id=workspace_a.id,
            tenant_id=tenant_a.id,
            role=ROLE_ADMIN,
            preset="extended",
            assigned_by_user_id=user_a.id,
            target_is_member=False,
        )
        assert ur.role == ROLE_ADMIN
        assert ur.is_active


@pytest.mark.django_db
def test_bootstrap_exception_does_not_apply_once_admin_exists(
    tenant_a, user_a, workspace_a
):
    """SEC-05 bootstrap is a one-time deadlock-breaker, not a standing hole:
    once a workspace has an active admin, a non-admin caller still can't
    self-assign admin."""
    svc = AuthorizationService()
    with active_tenant(tenant_a):
        svc.assign_role(
            actor_roles=(),
            actor_is_tenant_admin=False,
            target_user_id=user_a.id,
            workspace_id=workspace_a.id,
            tenant_id=tenant_a.id,
            role=ROLE_ADMIN,
            preset="extended",
            assigned_by_user_id=user_a.id,
            target_is_member=False,
        )
        second_user = User.objects.create(
            username="carol", email="carol@a.test", tenant=tenant_a
        )
        with pytest.raises(PermissionDenied):
            svc.assign_role(
                actor_roles=(),
                actor_is_tenant_admin=False,
                target_user_id=second_user.id,
                workspace_id=workspace_a.id,
                tenant_id=tenant_a.id,
                role=ROLE_ADMIN,
                preset="extended",
                assigned_by_user_id=second_user.id,
                target_is_member=False,
            )


@pytest.mark.django_db
def test_bootstrap_exception_does_not_apply_to_a_workspace_with_members(
    tenant_a, user_a, workspace_a
):
    """H-83: the SEC-05 bootstrap must not be a takeover path.

    A workspace that has an editor but no admin is *admin-less*, yet it is not
    unclaimed. A tenant user with no admin role may not self-assign admin there
    (previously they could, silently outranking the existing editor)."""
    svc = AuthorizationService()
    with active_tenant(tenant_a):
        UserRole.objects.create(
            tenant=tenant_a,
            user=user_a,
            workspace=workspace_a,
            role=ROLE_EDITOR,
        )
        second_user = User.objects.create(
            username="dave", email="dave@a.test", tenant=tenant_a
        )
        with pytest.raises(PermissionDenied):
            svc.assign_role(
                actor_roles=(),
                actor_is_tenant_admin=False,
                target_user_id=second_user.id,
                workspace_id=workspace_a.id,
                tenant_id=tenant_a.id,
                role=ROLE_ADMIN,
                preset="extended",
                assigned_by_user_id=second_user.id,
                target_is_member=False,
            )
        assert not UserRole.objects.filter(
            user_id=second_user.id, workspace_id=workspace_a.id, role=ROLE_ADMIN
        ).exists()


@pytest.mark.django_db
def test_admin_assignment_persists(tenant_a, user_a, workspace_a):
    svc = AuthorizationService()
    with active_tenant(tenant_a):
        svc.assign_role(
            actor_roles=(ROLE_ADMIN,),
            actor_is_tenant_admin=False,
            target_user_id=user_a.id,
            workspace_id=workspace_a.id,
            tenant_id=tenant_a.id,
            role=ROLE_EDITOR,
            preset="extended",
            assigned_by_user_id=user_a.id,
            target_is_member=True,
        )
        assert UserRole.objects.filter(
            user_id=user_a.id, workspace_id=workspace_a.id, role=ROLE_EDITOR
        ).exists()
