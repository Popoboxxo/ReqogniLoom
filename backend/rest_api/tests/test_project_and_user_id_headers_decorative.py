"""``X-Project-ID`` and ``X-User-ID`` are decorative on the REST surface (#2315).

Companion of ``test_workspace_id_header_decorative.py``, which pins
``X-Workspace-ID`` (audit track CR-22). ``X-Project-ID`` and ``X-User-ID`` ship
in the same vendor connection block and are documented as ignored, but the claim
rested on "no production read exists" plus the *sibling* header's behaviour —
never on direct evidence for these two
(``docs/se/reports/deep_audit/system-audit-2026-09/09-evidence-register.md``
§8.6.1 P2). A future refactor could start reading one of them without turning a
test red.

What is actually asserted (deliberately the same shape as the sibling module)
------------------------------------------------------------------------------
Not "the header does not cause a 403". The **same** authenticated principal is
authenticated twice — once with the header, once without — and the two resulting
:class:`~auth_tenancy.context.AuthContext` objects are compared field by field.
Equality is the claim: the header is decorative.

Why the headers cannot be live
------------------------------
``auth_tenancy.workspace_scope.resolve_request_workspace_id`` is the only place
REST resolves a request's target workspace, from exactly three sources: URL
kwargs, the ``workspace_id`` query parameter and the JSON body field. It reads no
HTTP header. ``AuthTenancyAuthentication.authenticate`` builds the identity from
the credential and the live user/role state, never from ``request.META`` beyond
the credential itself. These tests pin that from the outside.

The security-relevant case is the foreign one: the caller is admin in workspace A
only, and the header names a workspace they hold no role in (or one in another
tenant entirely). If the header were honoured it would either widen their
authority or move the call; instead it must change nothing.

The helpers below intentionally mirror the ``X-Workspace-ID`` module rather than
importing them, so the two files can be read side by side without a third
indirection.
"""
from __future__ import annotations

import time
import uuid
from datetime import timedelta

import pytest
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APIRequestFactory

from auth_tenancy.context import AuthContext
from auth_tenancy.jwt_tokens import encode_hs256
from auth_tenancy.models import ROLE_ADMIN, ROLE_EDITOR, UserRole
from auth_tenancy.rest import AuthTenancyAuthentication
from auth_tenancy.services.authentication import AuthenticationService
from auth_tenancy.workspace_scope import resolve_request_workspace_id
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Tenant, User, Workspace

_SECRET = "pu-header-test-jwt-signing-placeholder"
_JWT_OVERRIDES = dict(
    AUTH_JWT_SECRET=_SECRET,
    AUTH_JWT_ISSUER="reqflow",
    AUTH_JWT_AUDIENCE="reqflow-api",
    AUTH_JWT_TTL_SECONDS=3600,
)

#: A workspaceless endpoint: no workspace in the URL, no query, no body. Any
#: identity change observed here can therefore only have come from the header.
_ENDPOINT = "/api/v1/prompt-templates/"

#: ``(header name, DRF ``credentials()`` key)`` — the two headers under test.
_HEADERS = (
    pytest.param("X-Project-ID", "HTTP_X_PROJECT_ID", id="x-project-id"),
    pytest.param("X-User-ID", "HTTP_X_USER_ID", id="x-user-id"),
)

#: Header value kinds: a workspace in a foreign tenant, a same-tenant workspace
#: the caller holds no role in, a non-UUID string, and an empty value.
_HEADER_KINDS = ("cross_tenant", "same_tenant_no_role", "non_uuid", "empty")

#: Every field of :class:`AuthContext` that carries authority or provenance.
_IDENTITY_FIELDS = (
    "user_id",
    "tenant_id",
    "active_roles",
    "auth_method",
    "api_key_id",
    "tenant_name",
    "workspace_id",
    "actor_type",
    "agent_label",
    "scope",
    "api_key_workspace_ids",
)


def _tenant_with_two_workspaces() -> tuple[Tenant, User, Workspace, Workspace]:
    """Create one tenant, one user and two workspaces (A and B), no roles yet."""
    slug = f"puhdr-{uuid.uuid4().hex[:8]}"
    tenant = Tenant.objects.create(name=f"T-{slug}", slug=slug, is_active=True)
    user = User.objects.create(
        username=f"user-{slug}", email=f"{slug}@t.test", tenant=tenant
    )
    set_request_tenant(tenant.id)
    try:
        workspace_a = Workspace.objects.create(
            tenant=tenant, name=f"WS-A-{slug}", preset={"name": "extended"}
        )
        workspace_b = Workspace.objects.create(
            tenant=tenant, name=f"WS-B-{slug}", preset={"name": "extended"}
        )
    finally:
        clear_request_tenant()
    return tenant, user, workspace_a, workspace_b


def _other_tenant_workspace() -> Workspace:
    """Create a workspace in a *different* tenant than the caller's."""
    slug = f"puhdr-other-{uuid.uuid4().hex[:8]}"
    tenant = Tenant.objects.create(name=f"T-{slug}", slug=slug, is_active=True)
    set_request_tenant(tenant.id)
    try:
        return Workspace.objects.create(
            tenant=tenant, name=f"WS-X-{slug}", preset={"name": "extended"}
        )
    finally:
        clear_request_tenant()


def _grant(tenant: Tenant, user: User, workspace: Workspace, role: str) -> None:
    """Create a non-suspended role assignment for ``user`` in ``workspace``."""
    set_request_tenant(tenant.id)
    try:
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=role
        )
    finally:
        clear_request_tenant()


def _mint_bearer(user: User, tenant: Tenant, roles: list[str]) -> str:
    """Mint a valid JWT carrying ``roles`` as its (tenant-wide) roles claim."""
    now = int(time.time())
    return encode_hs256(
        {
            "user_id": str(user.id),
            "tenant_id": str(tenant.id),
            "roles": roles,
            "iss": "reqflow",
            "aud": "reqflow-api",
            "iat": now,
            "exp": now + 3600,
        },
        secret=_SECRET,
    )


def _authenticate(request) -> AuthContext:
    """Return the AuthContext the REST authenticator builds for ``request``."""
    try:
        _principal, context = AuthTenancyAuthentication().authenticate(request)
    finally:
        clear_request_tenant()
    return context


def _identity(context: AuthContext) -> dict:
    """Return every identity field of ``context`` as a comparable mapping."""
    return {name: getattr(context, name) for name in _IDENTITY_FIELDS}


def _header_value(kind: str, workspace_b: Workspace) -> str:
    """Return the concrete header value for a ``_HEADER_KINDS`` entry."""
    if kind == "cross_tenant":
        return str(_other_tenant_workspace().id)
    if kind == "same_tenant_no_role":
        return str(workspace_b.id)
    if kind == "non_uuid":
        return "not-a-uuid-at-all"
    return ""


# ---------------------------------------------------------------------------
# The headers are never consulted during request->workspace resolution
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("header_name,meta_key", _HEADERS)
@pytest.mark.parametrize(
    "header_value",
    [
        pytest.param("str(uuid4())", id="non-uuid-string"),
        pytest.param("", id="empty"),
        pytest.param("   ", id="whitespace"),
        pytest.param("0" * 8, id="wrong-length-hex"),
        pytest.param("../../etc/passwd", id="path-like"),
        pytest.param("null", id="literal-null"),
    ],
)
@override_settings(**_JWT_OVERRIDES)
def test_header_is_not_a_resolution_source(
    header_name: str, meta_key: str, header_value: str
) -> None:
    """``resolve_request_workspace_id`` must ignore the header outright.

    The mechanism assertion: the header is not a fourth resolution source, so no
    downstream role resolution can ever be steered by it. Every value yields
    ``None`` — the same answer as a request that carries no header at all.
    """
    request = APIRequestFactory().get(_ENDPOINT, **{meta_key: header_value})

    assert resolve_request_workspace_id(request) is None


@pytest.mark.django_db
@pytest.mark.parametrize("header_name,meta_key", _HEADERS)
@override_settings(**_JWT_OVERRIDES)
def test_header_is_ignored_even_with_a_resolvable_workspace(
    header_name: str, meta_key: str
) -> None:
    """A real workspace UUID in the header is still not a resolution source.

    Guards against a future implementation that merely *validates* the header
    before honouring it: the value here names an existing workspace of the
    caller's own tenant, so any "is this a real workspace?" short-circuit would
    resolve it.
    """
    _tenant, _user, _workspace_a, workspace_b = _tenant_with_two_workspaces()
    request = APIRequestFactory().get(_ENDPOINT, **{meta_key: str(workspace_b.id)})

    assert resolve_request_workspace_id(request) is None


# ---------------------------------------------------------------------------
# The resolved AuthContext is identical with and without the header
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("header_name,meta_key", _HEADERS)
@pytest.mark.parametrize("header_kind", _HEADER_KINDS)
@override_settings(**_JWT_OVERRIDES)
def test_bearer_auth_context_is_identical_with_and_without_the_header(
    header_name: str, meta_key: str, header_kind: str
) -> None:
    """Same principal, two requests, identical identity — the core claim."""
    tenant, user, workspace_a, workspace_b = _tenant_with_two_workspaces()
    _grant(tenant, user, workspace_a, ROLE_ADMIN)
    token = _mint_bearer(user, tenant, [ROLE_ADMIN, ROLE_EDITOR])
    header_value = _header_value(header_kind, workspace_b)

    without = _authenticate(
        APIRequestFactory().get(_ENDPOINT, HTTP_AUTHORIZATION=f"Bearer {token}")
    )
    with_header = _authenticate(
        APIRequestFactory().get(
            _ENDPOINT,
            HTTP_AUTHORIZATION=f"Bearer {token}",
            **{meta_key: header_value},
        )
    )

    # The header must not have silently become the target workspace, and must
    # not have shifted the resolved roles off the live user/role state.
    assert with_header.workspace_id is None
    assert with_header.workspace_id == without.workspace_id
    assert with_header.tenant_id == without.tenant_id == tenant.id
    assert with_header.user_id == without.user_id == user.id
    assert with_header.active_roles == without.active_roles == (ROLE_ADMIN,)
    assert with_header.actor_type == without.actor_type == "user"
    assert _identity(with_header) == _identity(without)


@pytest.mark.django_db
@pytest.mark.parametrize("header_name,meta_key", _HEADERS)
@pytest.mark.parametrize("header_kind", _HEADER_KINDS)
@override_settings(**_JWT_OVERRIDES)
def test_api_key_auth_context_is_identical_with_and_without_the_header(
    header_name: str, meta_key: str, header_kind: str
) -> None:
    """Same claim on the API-key surface, which also carries the fence fields.

    The API-key path adds ``actor_type``/``agent_label``/``scope``/
    ``api_key_workspace_ids`` to the identity, so comparing the whole field set
    also proves the header cannot disturb a workspace-fenced agent key.
    """
    tenant, user, workspace_a, workspace_b = _tenant_with_two_workspaces()
    _grant(tenant, user, workspace_a, ROLE_ADMIN)
    key = AuthenticationService().create_api_key(
        user_id=user.id,
        tenant_id=tenant.id,
        name="puhdr-user-key",
        principal_type="agent",
        agent_label="header-probe-agent",
        scope="write",
        workspace_ids=[str(workspace_a.id)],
        expires_at=timezone.now() + timedelta(days=1),
    )
    header_value = _header_value(header_kind, workspace_b)

    without = _authenticate(
        APIRequestFactory().get(_ENDPOINT, HTTP_X_API_KEY=key.plaintext)
    )
    with_header = _authenticate(
        APIRequestFactory().get(
            _ENDPOINT,
            HTTP_X_API_KEY=key.plaintext,
            **{meta_key: header_value},
        )
    )

    assert with_header.actor_type == without.actor_type == "agent"
    assert with_header.api_key_workspace_ids == without.api_key_workspace_ids
    assert with_header.workspace_id is None
    assert with_header.workspace_id == without.workspace_id
    assert with_header.tenant_id == without.tenant_id == tenant.id
    assert with_header.user_id == without.user_id == user.id
    assert with_header.active_roles == without.active_roles
    assert _identity(with_header) == _identity(without)


# ---------------------------------------------------------------------------
# The security-relevant case: a foreign workspace in the header resolves nothing
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("header_name,meta_key", _HEADERS)
@pytest.mark.parametrize("header_kind", ["cross_tenant", "same_tenant_no_role"])
@override_settings(**_JWT_OVERRIDES)
def test_foreign_workspace_in_the_header_does_not_change_the_resolved_workspace(
    header_name: str, meta_key: str, header_kind: str
) -> None:
    """A workspace the caller holds no role in must not become the target.

    Both directions are asserted: the header does not *supply* a workspace for a
    workspaceless request, and it does not *replace* the workspace named by an
    explicit query parameter.
    """
    tenant, user, workspace_a, workspace_b = _tenant_with_two_workspaces()
    _grant(tenant, user, workspace_a, ROLE_ADMIN)
    token = _mint_bearer(user, tenant, [ROLE_ADMIN])
    header_value = _header_value(header_kind, workspace_b)

    without = APIClient()
    without.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    plain = without.get(_ENDPOINT)

    with_header = APIClient()
    with_header.credentials(
        HTTP_AUTHORIZATION=f"Bearer {token}", **{meta_key: header_value}
    )
    decorated = with_header.get(_ENDPOINT)

    assert plain.status_code == 200, plain.content
    assert decorated.status_code == 200, decorated.content
    assert decorated.json() == plain.json()

    # The header is checked on the resolution step itself for the explicit
    # parameter case: the query parameter wins, the header is not consulted.
    request = APIRequestFactory().get(
        _ENDPOINT,
        {"workspace_id": str(workspace_a.id)},
        **{meta_key: header_value},
    )
    assert resolve_request_workspace_id(request) == workspace_a.id


# ---------------------------------------------------------------------------
# End-to-end: the endpoint's own authorization verdict is unchanged
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("header_name,meta_key", _HEADERS)
@pytest.mark.parametrize("header_kind", _HEADER_KINDS)
@override_settings(**_JWT_OVERRIDES)
def test_endpoint_authorization_is_identical_with_and_without_the_header(
    header_name: str, meta_key: str, header_kind: str
) -> None:
    """A real request pair: same status, same bytes, header or not.

    The unit-level comparison above pins the identity; this pins the observable
    consequence, so the claim holds for the caller and not only for the
    ``AuthContext`` dataclass.
    """
    tenant, user, workspace_a, workspace_b = _tenant_with_two_workspaces()
    _grant(tenant, user, workspace_a, ROLE_ADMIN)
    token = _mint_bearer(user, tenant, [ROLE_ADMIN])
    header_value = _header_value(header_kind, workspace_b)

    without = APIClient()
    without.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    plain = without.get(_ENDPOINT)

    with_header = APIClient()
    with_header.credentials(
        HTTP_AUTHORIZATION=f"Bearer {token}", **{meta_key: header_value}
    )
    decorated = with_header.get(_ENDPOINT)

    assert plain.status_code == 200, plain.content
    assert decorated.status_code == plain.status_code, decorated.content
    assert decorated.json() == plain.json()
    assert decorated.content == plain.content


@pytest.mark.django_db
@pytest.mark.parametrize("header_name,meta_key", _HEADERS)
@override_settings(**_JWT_OVERRIDES)
def test_header_naming_a_workspace_the_caller_holds_no_role_in_grants_nothing(
    header_name: str, meta_key: str
) -> None:
    """The negative of the escalation: the header cannot *grant* a role.

    The caller is admin in workspace A only. A POST that names workspace B in the
    URL *and* repeats it in the header must still be denied, so the header neither
    supplies the missing role nor substitutes for the URL kwarg.
    """
    tenant, user, workspace_a, workspace_b = _tenant_with_two_workspaces()
    _grant(tenant, user, workspace_a, ROLE_ADMIN)
    token = _mint_bearer(user, tenant, [ROLE_ADMIN])

    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    response = client.post(
        f"/api/v1/workspaces/{workspace_b.id}/needs/",
        {"title": "must-not-be-created"},
        format="json",
        **{meta_key: str(workspace_b.id)},
    )
    assert response.status_code == 403, response.content
