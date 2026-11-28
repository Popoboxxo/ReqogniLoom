"""S5.5 — the free-text addendum rule in the ``extended`` rigor preset.

Spec 2026-11-28 §4.4/§4.5 + plan slice S5.5. In the ``extended`` rigor the
free-text ``impact_assessment`` is an *addendum*, not the proof:

* writing a non-empty addendum requires a non-empty ``impact_override_reason``
  (supplied in the same call or already stored) and forces
  ``impact_source="hybrid"``;
* the addendum is capped at 10,000 characters;
* clearing the addendum needs no reason and detaches the ``hybrid``
  provenance again (back to ``analysis`` when a generated summary exists, else
  ``none``);
* the reason may be written on its own — it must not flip ``impact_source``;
* ``minimal``/``standard`` are unchanged;
* an unresolvable preset policy fails *closed*
  (``ChangeImpactPolicyUnavailableError``), never open.

Real rows throughout (no mocked ORM): the persistence side is exactly what a
REST/MCP caller gets.
"""
from __future__ import annotations

import uuid

import pytest

from application.base import ChangeImpactPolicyUnavailableError, ValidationError
from application.change_request_service import (
    IMPACT_ASSESSMENT_MAX_CHARS,
    ChangeRequestService,
)
from auth_tenancy.context import AuthContext, AuthMethod
from auth_tenancy.models import ROLE_ADMIN, UserRole
from persistence.models import ChangeRequest, Tenant, User, Workspace
from persistence.tenancy import TenantContext
from presets.exceptions import PresetPolicyUnavailable
from presets.gate import _invalidate_workspace

pytestmark = pytest.mark.django_db

_LONG = "x" * (IMPACT_ASSESSMENT_MAX_CHARS + 1)

#: Workspaces created by the current test — their gate caches are dropped
#: afterwards so no warm ``PresetConfig`` leaks into the next test (the gate
#: memoises per workspace and would otherwise short-circuit a monkeypatched
#: lookup).
_CREATED_WORKSPACES: list[str] = []


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def tenant() -> Tenant:
    return Tenant.objects.create(
        name="impact-freetext", slug=f"impact-ft-{uuid.uuid4().hex[:8]}"
    )


@pytest.fixture
def user(tenant: Tenant) -> User:
    return User.objects.create(
        username=f"impact-ft-{uuid.uuid4().hex[:8]}",
        email=f"impact-ft-{uuid.uuid4().hex[:8]}@t.test",
        tenant=tenant,
    )


def _workspace(tenant: Tenant, tier: str) -> Workspace:
    """Create a workspace on *tier* and drop its cached preset entry."""
    TenantContext.set_tenant(tenant.id)
    try:
        ws = Workspace.objects.create(
            tenant=tenant,
            name=f"WS-{tier}-{uuid.uuid4().hex[:6]}",
            preset={"name": tier},
        )
    finally:
        TenantContext.clear_tenant()
    _invalidate_workspace(str(ws.id))
    _CREATED_WORKSPACES.append(str(ws.id))
    return ws


@pytest.fixture
def workspace_extended(tenant: Tenant) -> Workspace:
    return _workspace(tenant, "extended")


@pytest.fixture
def workspace_standard(tenant: Tenant) -> Workspace:
    return _workspace(tenant, "standard")


@pytest.fixture
def workspace_minimal(tenant: Tenant) -> Workspace:
    return _workspace(tenant, "minimal")


@pytest.fixture
def ctx(user: User, tenant: Tenant, workspace_extended: Workspace) -> AuthContext:
    TenantContext.set_tenant(tenant.id)
    try:
        UserRole.objects.create(
            tenant=tenant,
            user=user,
            workspace=workspace_extended,
            role=ROLE_ADMIN,
        )
    finally:
        TenantContext.clear_tenant()
    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=(ROLE_ADMIN,),
        auth_method=AuthMethod.BEARER_TOKEN,
        workspace_id=workspace_extended.id,
        scope="write",
    )


@pytest.fixture(autouse=True)
def _drop_preset_cache():
    """Never let a warm gate cache decide a fail-closed test."""
    start = len(_CREATED_WORKSPACES)
    yield
    for ws_id in _CREATED_WORKSPACES[start:]:
        _invalidate_workspace(ws_id)
    del _CREATED_WORKSPACES[start:]


def _create_cr(workspace: Workspace, ctx: AuthContext, **overrides) -> ChangeRequest:
    TenantContext.set_tenant(ctx.tenant_id)
    try:
        return ChangeRequestService().create_change_request(
            workspace_id=workspace.id,
            title=overrides.pop("title", "Rework the interface"),
            ctx=ctx,
            description="desc",
            **overrides,
        )
    finally:
        TenantContext.clear_tenant()


def _update(cr: ChangeRequest, ctx: AuthContext, **kwargs) -> ChangeRequest:
    TenantContext.set_tenant(ctx.tenant_id)
    try:
        return ChangeRequestService().update_change_request(cr.id, ctx, **kwargs)
    finally:
        TenantContext.clear_tenant()


def _reload(cr: ChangeRequest) -> ChangeRequest:
    TenantContext.set_tenant(cr.tenant_id)
    try:
        return ChangeRequest.objects.get(pk=cr.id)
    finally:
        TenantContext.clear_tenant()


# ---------------------------------------------------------------------------
# extended — addendum rule
# ---------------------------------------------------------------------------


def test_extended_assessment_without_reason_is_refused(
    workspace_extended: Workspace, ctx: AuthContext
) -> None:
    cr = _create_cr(workspace_extended, ctx)

    with pytest.raises(ValidationError) as exc:
        _update(cr, ctx, impact_assessment="we need to touch two subsystems")

    assert "impact_override_reason" in str(exc.value)
    stored = _reload(cr)
    assert stored.impact_assessment == ""
    assert stored.impact_source == "none"


def test_extended_assessment_with_reason_sets_hybrid(
    workspace_extended: Workspace, ctx: AuthContext
) -> None:
    cr = _create_cr(workspace_extended, ctx)

    _update(
        cr,
        ctx,
        impact_assessment="we need to touch two subsystems",
        impact_override_reason="CCB agreed on the manual addendum",
    )

    stored = _reload(cr)
    assert stored.impact_assessment == "we need to touch two subsystems"
    assert stored.impact_override_reason == "CCB agreed on the manual addendum"
    assert stored.impact_source == "hybrid"


def test_extended_stored_reason_is_reused(
    workspace_extended: Workspace, ctx: AuthContext
) -> None:
    """The effective reason may come from the row, not the same call."""
    cr = _create_cr(workspace_extended, ctx)
    _update(cr, ctx, impact_override_reason="first justification")
    assert _reload(cr).impact_source == "none"

    _update(cr, ctx, impact_assessment="second revision of the addendum")

    stored = _reload(cr)
    assert stored.impact_assessment == "second revision of the addendum"
    assert stored.impact_source == "hybrid"
    assert stored.impact_override_reason == "first justification"


def test_extended_assessment_over_cap_is_refused(
    workspace_extended: Workspace, ctx: AuthContext
) -> None:
    cr = _create_cr(workspace_extended, ctx)

    with pytest.raises(ValidationError) as exc:
        _update(cr, ctx, impact_assessment=_LONG, impact_override_reason="why")

    assert "10,000" in str(exc.value)
    assert _reload(cr).impact_assessment == ""


def test_extended_reason_only_does_not_flip_source(
    workspace_extended: Workspace, ctx: AuthContext
) -> None:
    cr = _create_cr(workspace_extended, ctx)

    _update(cr, ctx, impact_override_reason="planned justification")

    stored = _reload(cr)
    assert stored.impact_override_reason == "planned justification"
    assert stored.impact_assessment == ""
    assert stored.impact_source == "none"


def test_extended_clearing_the_addendum_detaches_hybrid(
    workspace_extended: Workspace, ctx: AuthContext
) -> None:
    """No reason is needed to *remove* the addendum, and hybrid is released."""
    cr = _create_cr(workspace_extended, ctx)
    _update(cr, ctx, impact_assessment="addendum", impact_override_reason="why")
    assert _reload(cr).impact_source == "hybrid"

    _update(cr, ctx, impact_assessment="")

    stored = _reload(cr)
    assert stored.impact_assessment == ""
    assert stored.impact_source == "none"
    # The audited justification survives; only the addendum is gone.
    assert stored.impact_override_reason == "why"


def test_extended_clearing_the_addendum_falls_back_to_analysis(
    workspace_extended: Workspace, ctx: AuthContext
) -> None:
    """A generated summary keeps the row at ``analysis``, never ``none``."""
    cr = _create_cr(workspace_extended, ctx)
    _update(cr, ctx, impact_assessment="addendum", impact_override_reason="why")
    TenantContext.set_tenant(cr.tenant_id)
    try:
        ChangeRequest.objects.filter(pk=cr.id).update(summary_run_id=uuid.uuid4())
    finally:
        TenantContext.clear_tenant()

    _update(cr, ctx, impact_assessment="")

    assert _reload(cr).impact_source == "analysis"


def test_extended_clearing_the_reason_while_hybrid_is_refused(
    workspace_extended: Workspace, ctx: AuthContext
) -> None:
    """Never write against ck_change_request_hybrid_override_reason."""
    cr = _create_cr(workspace_extended, ctx)
    _update(cr, ctx, impact_assessment="addendum", impact_override_reason="why")

    with pytest.raises(ValidationError) as exc:
        _update(cr, ctx, impact_override_reason="")

    assert "impact_assessment" in str(exc.value)
    stored = _reload(cr)
    assert stored.impact_source == "hybrid"
    assert stored.impact_override_reason == "why"


# ---------------------------------------------------------------------------
# minimal / standard — unchanged
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tier_fixture", ("workspace_standard", "workspace_minimal"))
def test_off_tiers_write_the_addendum_without_a_reason(
    tier_fixture: str, tenant: Tenant, request
) -> None:
    workspace: Workspace = request.getfixturevalue(tier_fixture)
    workspace_id = workspace.id
    TenantContext.set_tenant(tenant.id)
    try:
        user = User.objects.create(
            username=f"off-{uuid.uuid4().hex[:8]}",
            email=f"off-{uuid.uuid4().hex[:8]}@t.test",
            tenant=tenant,
        )
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=ROLE_ADMIN
        )
    finally:
        TenantContext.clear_tenant()
    ctx = AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=(ROLE_ADMIN,),
        auth_method=AuthMethod.BEARER_TOKEN,
        workspace_id=workspace_id,
        scope="write",
    )
    cr = _create_cr(workspace, ctx)

    _update(cr, ctx, impact_assessment="free text, no reason needed")

    stored = _reload(cr)
    assert stored.impact_assessment == "free text, no reason needed"
    assert stored.impact_override_reason == ""
    assert stored.impact_source == "none"


# ---------------------------------------------------------------------------
# strict seam — fail closed
# ---------------------------------------------------------------------------


def test_policy_lookup_failure_fails_closed(
    workspace_extended: Workspace, ctx: AuthContext, monkeypatch
) -> None:
    cr = _create_cr(workspace_extended, ctx)

    def _boom(_workspace_id: str) -> bool:
        raise PresetPolicyUnavailable(
            workspace_id=str(workspace_extended.id),
            feature_key="structured_change_impact",
            reason="lookup failed: ConnectionError",
        )

    monkeypatch.setattr(
        "presets.services.structured_change_impact_enabled_strict", _boom
    )

    with pytest.raises(ChangeImpactPolicyUnavailableError):
        _update(cr, ctx, impact_assessment="addendum")

    stored = _reload(cr)
    assert stored.impact_assessment == ""
    assert stored.impact_source == "none"
