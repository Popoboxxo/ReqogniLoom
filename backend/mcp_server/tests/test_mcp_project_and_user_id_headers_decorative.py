"""``X-Project-ID`` and ``X-User-ID`` are decorative at the MCP surface (#2315).

Companion of ``test_mcp_workspace_id_header_decorative.py``, which pins
``X-Workspace-ID`` (audit track CR-22). ``X-Project-ID`` and ``X-User-ID`` ride
in the same vendor connection block and were equally claimed to be ignored, but
the claim rested only on the absence of production reads plus the *sibling*
header's behaviour — never on direct evidence for these two. A future refactor
could start reading one of them without turning a test red.

The mechanism is the same one the ``X-Workspace-ID`` module pins: the HTTP view
forwards exactly three headers into the protocol layer
(``mcp_server/views.py``, ``_extract_django_headers``) — ``HTTP_X_API_KEY``,
``X-API-Key`` and ``HTTP_AUTHORIZATION`` — and
``TransportAdapter.extract_api_key`` reads only ``Authorization`` and
``X-API-Key`` (plus ``params.api_key`` on stdio). There is no channel by which a
project or a user could arrive from a header, so ``tools/call`` can never be
re-attributed by one.

Asserted per header, on the same call made twice by the same key — once with the
header, once without:

* the view's header extraction carries no project/user channel at all;
* ``workspace.get_context`` echoes a byte-identical identity (tenant, user,
  roles, resolved workspace), and that identity is genuinely the caller's;
* an explicit ``workspace_id`` parameter still wins — the header cannot redirect
  the call to a workspace the caller names only in a header;
* a header value naming a **foreign** workspace changes no resolution;
* a Viewer's write denial is unchanged, and an anonymous call still fails
  ``AUTH_FAILED``.

Header variants cover CR-22's "beliebige Werte": a workspace in a foreign
tenant, a workspace in the caller's own tenant where the caller holds no role, a
non-UUID string, and an empty value.
"""
from __future__ import annotations

from typing import Any

import pytest
from django.test import Client, RequestFactory

from mcp_server.tests.helpers import (
    extract_error_code,
    extract_result,
    post_mcp,
)
from mcp_server.views import _extract_django_headers
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Tenant, Workspace

#: The identity block ``workspace.get_context`` echoes for its caller.
_IDENTITY_KEYS = ("tenant_id", "user_id", "active_roles", "workspace_id")

#: ``(header name, Django META key)`` — the two headers under test (#2315).
_HEADERS = (
    pytest.param("X-Project-ID", "HTTP_X_PROJECT_ID", id="x-project-id"),
    pytest.param("X-User-ID", "HTTP_X_USER_ID", id="x-user-id"),
)

#: Header value kinds, per CR-22's "beliebige Werte".
_HEADER_KINDS = ("cross_tenant", "same_tenant_no_role", "non_uuid", "empty")

#: The headers the view is allowed to forward, and nothing else.
_FORWARDED_HEADERS = {"HTTP_X_API_KEY", "X-API-Key", "HTTP_AUTHORIZATION"}

#: A synthetic, present credential. This test asserts which header *names* the
#: view forwards, never their values.
_PLACEHOLDER_CREDENTIAL = "reqlo_test_placeholder_token"


@pytest.fixture
def other_tenant_workspace() -> Workspace:
    """A workspace in a *different* tenant than the e2e tenant."""
    slug = f"mcp-pu-hdr-other-{Tenant.objects.count()}"
    tenant = Tenant.objects.create(name=f"T-{slug}", slug=slug, is_active=True)
    set_request_tenant(tenant.id)
    try:
        return Workspace.objects.create(
            tenant=tenant, name=f"WS-X-{slug}", preset={"name": "extended"}
        )
    finally:
        clear_request_tenant()


@pytest.fixture
def unroled_workspace(e2e_tenant: Tenant) -> Workspace:
    """A second workspace of the e2e tenant that no e2e user holds a role in."""
    set_request_tenant(e2e_tenant.id)
    try:
        return Workspace.objects.create(
            tenant=e2e_tenant, name="WS-PU-UNROLED", preset={"name": "extended"}
        )
    finally:
        clear_request_tenant()


def _header_value(kind: str, other: Workspace, unroled: Workspace) -> str:
    """Return the concrete header value for a ``_HEADER_KINDS`` entry."""
    if kind == "cross_tenant":
        return str(other.id)
    if kind == "same_tenant_no_role":
        return str(unroled.id)
    if kind == "non_uuid":
        return "not-a-uuid-at-all"
    return ""


def _context(response) -> dict[str, Any]:
    """Return the ``workspace_context`` payload of a ``workspace.get_context`` reply."""
    return extract_result(response)["workspace_context"]


# ---------------------------------------------------------------------------
# The transport drops the headers
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("header_name,meta_key", _HEADERS)
@pytest.mark.parametrize("header_value", ["", "not-a-uuid", "0" * 8, "a b c"])
def test_mcp_transport_does_not_forward_these_headers(
    header_name: str, meta_key: str, header_value: str
) -> None:
    """``_extract_django_headers`` must carry no project/user channel at all.

    The boundary assertion: whatever the protocol layer does, it can never see
    the header, because the view's extraction step returns a fixed three-key
    mapping. A future change that adds one of these here becomes a deliberate,
    test-visible act rather than an accident.
    """
    request = RequestFactory().post(
        "/mcp/",
        data=b"{}",
        content_type="application/json",
        HTTP_X_API_KEY=_PLACEHOLDER_CREDENTIAL,
        HTTP_AUTHORIZATION=f"Bearer {_PLACEHOLDER_CREDENTIAL}",
        **{meta_key: header_value},
    )

    headers = _extract_django_headers(request)

    assert meta_key not in headers
    assert header_name not in headers
    assert set(headers) == _FORWARDED_HEADERS


# ---------------------------------------------------------------------------
# The resolved identity is identical with and without the header
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("header_name,meta_key", _HEADERS)
@pytest.mark.parametrize("header_kind", _HEADER_KINDS)
def test_get_context_identity_is_identical_with_and_without_the_header(
    admin_client: Client,
    e2e_userrole_admin,
    e2e_tenant: Tenant,
    e2e_workspace: Workspace,
    other_tenant_workspace: Workspace,
    unroled_workspace: Workspace,
    header_name: str,
    meta_key: str,
    header_kind: str,
) -> None:
    """Core contract at the MCP surface: same call, same identity, byte for byte.

    ``workspace.get_context`` is called with **no** ``workspace_id`` parameter,
    so the header is the only thing that could possibly supply a workspace. The
    whole body must be identical either way — the JSON-RPC envelope carries no
    volatile field, so equality is asserted on the bytes as well as on the
    identity fields.
    """
    header_value = _header_value(
        header_kind, other_tenant_workspace, unroled_workspace
    )

    plain = post_mcp(admin_client, "workspace.get_context", {})
    decorated = post_mcp(
        admin_client,
        "workspace.get_context",
        {},
        extra_headers={meta_key: header_value},
    )

    assert plain.status_code == decorated.status_code == 200, decorated.content

    plain_context = _context(plain)
    decorated_context = _context(decorated)

    for key in _IDENTITY_KEYS:
        assert decorated_context[key] == plain_context[key], (
            f"{header_name} changed the resolved {key!r}"
        )
    assert decorated_context == plain_context
    assert decorated.content == plain.content, (
        f"{header_name} changed the response body"
    )

    # Equality alone would be satisfied by two empty identities, so pin that the
    # identity is genuinely the caller's and genuinely non-trivial.
    assert decorated_context["tenant_id"] == str(e2e_tenant.id)
    assert decorated_context["active_roles"] == ["admin"]
    assert decorated_context["workspace_id"] is None


@pytest.mark.django_db
@pytest.mark.parametrize("header_name,meta_key", _HEADERS)
@pytest.mark.parametrize("header_kind", ["cross_tenant", "same_tenant_no_role"])
def test_header_cannot_override_the_explicit_workspace_parameter(
    admin_client: Client,
    e2e_userrole_admin,
    e2e_workspace: Workspace,
    other_tenant_workspace: Workspace,
    unroled_workspace: Workspace,
    header_name: str,
    meta_key: str,
    header_kind: str,
) -> None:
    """An explicit ``workspace_id`` param must win; the header cannot redirect it.

    The parameter names a workspace the caller is admin in; the header names one
    they are not. If the header were live it would either hijack the target or
    fail the call. Instead the result must describe the parameter's workspace,
    unchanged.
    """
    header_value = _header_value(
        header_kind, other_tenant_workspace, unroled_workspace
    )
    params = {"workspace_id": str(e2e_workspace.id)}

    plain = post_mcp(admin_client, "workspace.get_context", params)
    decorated = post_mcp(
        admin_client,
        "workspace.get_context",
        params,
        extra_headers={meta_key: header_value},
    )

    assert plain.status_code == decorated.status_code == 200, decorated.content

    plain_context = _context(plain)
    decorated_context = _context(decorated)

    assert decorated_context == plain_context
    assert decorated_context["workspace_id"] == str(e2e_workspace.id)


# ---------------------------------------------------------------------------
# The security-relevant part: a foreign workspace in the header resolves nothing
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("header_name,meta_key", _HEADERS)
@pytest.mark.parametrize("header_kind", ["cross_tenant", "same_tenant_no_role"])
def test_header_naming_a_foreign_workspace_does_not_change_the_resolved_workspace(
    admin_client: Client,
    e2e_userrole_admin,
    e2e_tenant: Tenant,
    e2e_workspace: Workspace,
    other_tenant_workspace: Workspace,
    unroled_workspace: Workspace,
    header_name: str,
    meta_key: str,
    header_kind: str,
) -> None:
    """A foreign workspace UUID in the header must not become the target.

    This is the escalation the header would enable if it were honoured: the
    caller is admin in :func:`e2e_workspace` and holds no role in the workspace
    the header names, so a live header would either widen their authority or move
    the call. Both answers are asserted here — ``workspace_id`` stays ``None``
    for a workspaceless call, and the tenant/user are the caller's own.
    """
    foreign = (
        other_tenant_workspace
        if header_kind == "cross_tenant"
        else unroled_workspace
    )

    plain = post_mcp(admin_client, "workspace.get_context", {})
    decorated = post_mcp(
        admin_client,
        "workspace.get_context",
        {},
        extra_headers={meta_key: str(foreign.id)},
    )

    plain_context = _context(plain)
    decorated_context = _context(decorated)

    assert decorated_context["workspace_id"] is None
    assert decorated_context["workspace_id"] == plain_context["workspace_id"]
    assert decorated_context["tenant_id"] == plain_context["tenant_id"]
    assert decorated_context["tenant_id"] == str(e2e_tenant.id)
    assert decorated_context["user_id"] == plain_context["user_id"]
    assert decorated_context["active_roles"] == plain_context["active_roles"]


# ---------------------------------------------------------------------------
# The write path's authorisation verdict is unchanged
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("header_name,meta_key", _HEADERS)
def test_write_denial_is_identical_with_and_without_the_header(
    viewer_client: Client,
    e2e_userrole_viewer,
    e2e_workspace: Workspace,
    other_tenant_workspace: Workspace,
    header_name: str,
    meta_key: str,
) -> None:
    """A Viewer is denied the same write with and without the header.

    The write is ``link_type.create``: a workspaceless WRITE tool, so its gate is
    evaluated against the caller's tenant-wide role aggregate. The header names a
    workspace the viewer holds no role in; it must neither grant the write nor
    change the error. Doubled assertion (transport status + JSON-RPC error code)
    follows the convention of the neighbouring MCP tests.
    """
    params: dict[str, Any] = {"key": "w1neg-pu-header-key", "definition": {"k": "v"}}

    plain = post_mcp(viewer_client, "link_type.create", params)
    decorated = post_mcp(
        viewer_client,
        "link_type.create",
        params,
        extra_headers={meta_key: str(other_tenant_workspace.id)},
    )

    assert plain.status_code == decorated.status_code, decorated.content
    assert extract_error_code(plain) == extract_error_code(decorated)
    assert extract_error_code(decorated) == "PERMISSION_DENIED"


# ---------------------------------------------------------------------------
# The headers are not an authentication channel
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("header_name,meta_key", _HEADERS)
def test_unauthenticated_call_fails_the_same_way_with_the_header(
    other_tenant_workspace: Workspace, header_name: str, meta_key: str
) -> None:
    """Without a key, the header must not rescue the call in any way.

    A header that could influence authentication or identity would turn this
    from an inert decoration into a credential, which is the exact class CR-22
    rules out.
    """
    client = Client()

    plain = post_mcp(client, "workspace.get_context", {})
    decorated = post_mcp(
        client,
        "workspace.get_context",
        {},
        extra_headers={meta_key: str(other_tenant_workspace.id)},
    )

    assert plain.status_code == decorated.status_code
    assert extract_error_code(plain) == extract_error_code(decorated) == "AUTH_FAILED"
