"""``glossary.reference_*`` MCP tools (#2214, item 4 of seven).

The three REST ``references/*`` actions of the glossary surface
(``#1266``) had no MCP twin. These tests drive the real
``ToolRegistry.dispatch_request`` stack (API-key auth → workspace fence → RBAC
→ tier gate → tool group → ``GlossaryReferenceService``) against real rows:

* ``reference_resolve`` reports the drift flag of a version-pinned token;
* ``reference_insert`` writes the usage trace link and refuses an unknown term;
* ``reference_upgrade_to_head`` rewrites a pinned token to head;
* a workspace the caller holds no role in is refused for all three, with the
  service never reached (the required ``workspace_id`` is the authorization
  fence);
* the read/write classification: a ``read_only``-scoped key may call the two
  reads, never the write.
"""
from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import patch

import pytest

from application.glossary_service import GlossaryService
from auth_tenancy.context import AuthContext, AuthMethod
from mcp_server.management.commands.export_tool_manifest import build_manifest
from mcp_server.tool_registry import ToolRegistry
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Artifact, GlossaryTerm, Requirement, TraceLink, Workspace
from presets.models import WorkspacePresetConfig

pytestmark = pytest.mark.django_db

EXPECTED_TOOLS = {
    "glossary.reference_resolve": False,
    "glossary.reference_insert": True,
    "glossary.reference_upgrade_to_head": False,
}


@pytest.fixture(autouse=True)
def _roles(e2e_userrole_admin, e2e_userrole_member, e2e_userrole_viewer):
    return None


def _dispatch(tool_name: str, params: dict[str, Any], api_key: str):
    return ToolRegistry().dispatch_request(
        tool_name=tool_name, params=params, api_key=api_key
    )


def _ctx(tenant, user, roles=("editor",)) -> AuthContext:
    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=roles,
        auth_method=AuthMethod.BEARER_TOKEN,
    )


def _term(tenant, workspace, user, *, term="Autopilot", definition="v1 def"):
    """Create a GlossaryTerm (v1) plus its backing Artifact in *workspace*."""
    set_request_tenant(tenant.id)
    try:
        return GlossaryService().create(
            _ctx(tenant, user), workspace.id, term, definition
        )
    finally:
        clear_request_tenant()


def _bump_term(tenant, workspace, user, term_id, definition="v2 def"):
    """Write a second revision, so a ``@1`` pin drifts."""
    set_request_tenant(tenant.id)
    try:
        return GlossaryService().update(
            _ctx(tenant, user), term_id, definition=definition
        )
    finally:
        clear_request_tenant()


def _requirement(tenant, workspace, title="Req") -> Requirement:
    set_request_tenant(tenant.id)
    try:
        artifact = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="Requirement"
        )
        return Requirement.objects.create(
            tenant=tenant, artifact=artifact, title=title, description="d"
        )
    finally:
        clear_request_tenant()


def _other_workspace(tenant, name="Anderer WS") -> Workspace:
    """Workspace B in the same tenant; the caller holds no role there."""
    set_request_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=tenant, name=name, is_active=True, preset={"name": "standard"}
        )
    finally:
        clear_request_tenant()
    WorkspacePresetConfig.unscoped.create(
        tenant=tenant,
        workspace=workspace,
        active_tier="extended",
        terminology_profile="dev_mode",
        downgrade_policy="allow",
    )
    return workspace


def _read_only_key(user, tenant) -> str:
    """Create a ``read_only``-scoped API key for *user* and return its plaintext."""
    from auth_tenancy.models import ApiKey
    from auth_tenancy.services.authentication import (
        generate_api_key_plaintext,
        hash_api_key,
    )

    plaintext = generate_api_key_plaintext()
    ApiKey.unscoped.create(
        tenant=tenant,
        user=user,
        name=f"ro-{uuid.uuid4().hex[:6]}",
        key_hash=hash_api_key(plaintext),
        scope="read_only",
        revoked_at=None,
    )
    return plaintext


# ---------------------------------------------------------------------------
# Catalogue + classification
# ---------------------------------------------------------------------------


def test_group_advertises_three_tools_with_the_right_write_flag() -> None:
    manifest = build_manifest()
    published = {
        tool["name"]: tool["is_write"]
        for tool in manifest["tools"]
        if tool["prefix"] == "glossary"
    }

    for name, is_write in EXPECTED_TOOLS.items():
        assert published[name] is is_write, name


def test_registry_classifies_reads_and_write() -> None:
    registry = ToolRegistry()
    registry._ensure_groups()
    for name, is_write in EXPECTED_TOOLS.items():
        assert registry._is_write_tool(name) is is_write, name


def test_generic_glossary_tools_still_routed_through_the_shared_prefix() -> None:
    """The reference group forwards every other ``glossary.*`` call."""
    registry = ToolRegistry()
    registry._ensure_groups()
    names = {schema["name"] for schema in registry._groups["glossary"].get_tool_schemas()}

    assert {"glossary.read", "glossary.query", "glossary.create"} <= names
    assert set(EXPECTED_TOOLS) <= names


# ---------------------------------------------------------------------------
# reference_resolve
# ---------------------------------------------------------------------------


def test_resolve_reports_drift_for_version_pinned_token(
    e2e_tenant, e2e_workspace, e2e_user_member, e2e_api_key_member
) -> None:
    term = _term(e2e_tenant, e2e_workspace, e2e_user_member)
    _bump_term(e2e_tenant, e2e_workspace, e2e_user_member, term.id)
    token = f"[[glossary:{term.artifact_id}@1]]"

    result = _dispatch(
        "glossary.reference_resolve",
        {"workspace_id": str(e2e_workspace.id), "text": f"uses {token} here"},
        e2e_api_key_member,
    )

    assert result.success, (result.error_code, result.message)
    payload = result.data
    assert payload["mode"] == "pinned"
    assert payload["has_drift"] is True
    assert len(payload["references"]) == 1
    reference = payload["references"][0]
    assert reference["global_uuid"] == str(term.artifact_id)
    assert reference["requested_revision"] == 1
    assert reference["resolved_revision"] == 1
    assert reference["head_revision"] == 2
    assert reference["drift"] is True


def test_resolve_has_no_drift_for_head_token(
    e2e_tenant, e2e_workspace, e2e_user_member, e2e_api_key_member
) -> None:
    term = _term(e2e_tenant, e2e_workspace, e2e_user_member)

    result = _dispatch(
        "glossary.reference_resolve",
        {
            "workspace_id": str(e2e_workspace.id),
            "text": f"[[glossary:{term.artifact_id}]]",
        },
        e2e_api_key_member,
    )

    assert result.success, result
    assert result.data["has_drift"] is False
    assert result.data["references"][0]["resolved_revision"] == 1


def test_resolve_empty_text_returns_mode_and_no_references(
    e2e_workspace, e2e_api_key_member
) -> None:
    result = _dispatch(
        "glossary.reference_resolve",
        {"workspace_id": str(e2e_workspace.id)},
        e2e_api_key_member,
    )

    assert result.success, result
    assert result.data["references"] == []


def test_resolve_unknown_param_rejected(e2e_workspace, e2e_api_key_member) -> None:
    result = _dispatch(
        "glossary.reference_resolve",
        {"workspace_id": str(e2e_workspace.id), "nope": 1},
        e2e_api_key_member,
    )

    assert not result.success
    assert result.error_code == "VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# reference_insert
# ---------------------------------------------------------------------------


def test_insert_creates_usage_trace_link(
    e2e_tenant, e2e_workspace, e2e_user_member, e2e_api_key_member
) -> None:
    term = _term(e2e_tenant, e2e_workspace, e2e_user_member)
    source = _requirement(e2e_tenant, e2e_workspace)

    result = _dispatch(
        "glossary.reference_insert",
        {
            "workspace_id": str(e2e_workspace.id),
            "source_artifact_id": str(source.artifact_id),
            "global_uuid": str(term.artifact_id),
        },
        e2e_api_key_member,
    )

    assert result.success, (result.error_code, result.message)
    payload = result.data
    assert payload["token"] == f"[[glossary:{term.artifact_id}@1]]"
    assert payload["link_type"] == "references"
    assert payload["version"] == 1

    links = TraceLink.unscoped.filter(
        source_id=source.artifact_id,
        target_id=term.artifact_id,
    )
    assert links.count() == 1
    assert links.first().link_type == "references"


def test_insert_is_idempotent_for_an_existing_edge(
    e2e_tenant, e2e_workspace, e2e_user_member, e2e_api_key_member
) -> None:
    term = _term(e2e_tenant, e2e_workspace, e2e_user_member)
    source = _requirement(e2e_tenant, e2e_workspace)
    params = {
        "workspace_id": str(e2e_workspace.id),
        "source_artifact_id": str(source.artifact_id),
        "global_uuid": str(term.artifact_id),
    }

    first = _dispatch("glossary.reference_insert", params, e2e_api_key_member)
    second = _dispatch("glossary.reference_insert", params, e2e_api_key_member)

    assert first.success and second.success, (first, second)
    assert TraceLink.unscoped.filter(
        source_id=source.artifact_id, target_id=term.artifact_id
    ).count() == 1


def test_insert_unknown_term_not_found(
    e2e_workspace, e2e_user_member, e2e_api_key_member
) -> None:
    result = _dispatch(
        "glossary.reference_insert",
        {
            "workspace_id": str(e2e_workspace.id),
            "source_artifact_id": str(uuid.uuid4()),
            "global_uuid": str(uuid.uuid4()),
        },
        e2e_api_key_member,
    )

    assert not result.success
    assert result.error_code == "NOT_FOUND"
    assert TraceLink.unscoped.count() == 0


# ---------------------------------------------------------------------------
# reference_upgrade_to_head
# ---------------------------------------------------------------------------


def test_upgrade_rewrites_pinned_token_to_head(
    e2e_tenant, e2e_workspace, e2e_user_member, e2e_api_key_member
) -> None:
    term = _term(e2e_tenant, e2e_workspace, e2e_user_member)
    _bump_term(e2e_tenant, e2e_workspace, e2e_user_member, term.id)
    text = f"before [[glossary:{term.artifact_id}@1]] after"

    result = _dispatch(
        "glossary.reference_upgrade_to_head",
        {"workspace_id": str(e2e_workspace.id), "text": text},
        e2e_api_key_member,
    )

    assert result.success, (result.error_code, result.message)
    assert result.data["upgraded"] == 1
    assert result.data["text"] == f"before [[glossary:{term.artifact_id}@2]] after"


def test_upgrade_leaves_head_tokens_untouched(
    e2e_tenant, e2e_workspace, e2e_user_member, e2e_api_key_member
) -> None:
    term = _term(e2e_tenant, e2e_workspace, e2e_user_member)
    text = f"[[glossary:{term.artifact_id}]]"

    result = _dispatch(
        "glossary.reference_upgrade_to_head",
        {"workspace_id": str(e2e_workspace.id), "text": text},
        e2e_api_key_member,
    )

    assert result.success, result
    assert result.data == {"text": text, "upgraded": 0}


def test_upgrade_unknown_term_token_is_left_alone(
    e2e_workspace, e2e_api_key_member
) -> None:
    unknown = uuid.uuid4()
    text = f"[[glossary:{unknown}@1]]"

    result = _dispatch(
        "glossary.reference_upgrade_to_head",
        {"workspace_id": str(e2e_workspace.id), "text": text},
        e2e_api_key_member,
    )

    assert result.success, result
    assert result.data == {"text": text, "upgraded": 0}


def test_upgrade_persists_nothing(
    e2e_tenant, e2e_workspace, e2e_user_member, e2e_api_key_member
) -> None:
    """The upgrade rewrites the returned text only; the term row is untouched."""
    term = _term(e2e_tenant, e2e_workspace, e2e_user_member)
    _bump_term(e2e_tenant, e2e_workspace, e2e_user_member, term.id)

    _dispatch(
        "glossary.reference_upgrade_to_head",
        {
            "workspace_id": str(e2e_workspace.id),
            "text": f"[[glossary:{term.artifact_id}@1]]",
        },
        e2e_api_key_member,
    )

    stored = GlossaryTerm.unscoped.get(id=term.id)
    assert stored.version == 2
    assert stored.definition == "v2 def"


# ---------------------------------------------------------------------------
# Foreign workspace — the required workspace_id is the fence
# ---------------------------------------------------------------------------


def test_resolve_foreign_workspace_denied_and_service_not_called(
    e2e_tenant, e2e_workspace, e2e_user_member, e2e_api_key_member
) -> None:
    foreign = _other_workspace(e2e_tenant)

    with patch(
        "mcp_server.tools.glossary_reference.GlossaryReferenceService"
    ) as service:
        result = _dispatch(
            "glossary.reference_resolve",
            {"workspace_id": str(foreign.id), "text": "x"},
            e2e_api_key_member,
        )

    assert not result.success
    assert result.error_code == "PERMISSION_DENIED"
    assert not service.called


def test_insert_foreign_workspace_denied_and_service_not_called(
    e2e_tenant, e2e_workspace, e2e_user_member, e2e_api_key_member
) -> None:
    foreign = _other_workspace(e2e_tenant)

    with patch(
        "mcp_server.tools.glossary_reference.GlossaryReferenceService"
    ) as service:
        result = _dispatch(
            "glossary.reference_insert",
            {
                "workspace_id": str(foreign.id),
                "source_artifact_id": str(uuid.uuid4()),
                "global_uuid": str(uuid.uuid4()),
            },
            e2e_api_key_member,
        )

    assert not result.success
    assert result.error_code == "PERMISSION_DENIED"
    assert not service.called
    assert TraceLink.unscoped.count() == 0


def test_upgrade_foreign_workspace_denied_and_service_not_called(
    e2e_tenant, e2e_workspace, e2e_user_member, e2e_api_key_member
) -> None:
    foreign = _other_workspace(e2e_tenant)

    with patch(
        "mcp_server.tools.glossary_reference.GlossaryReferenceService"
    ) as service:
        result = _dispatch(
            "glossary.reference_upgrade_to_head",
            {"workspace_id": str(foreign.id), "text": "x"},
            e2e_api_key_member,
        )

    assert not result.success
    assert result.error_code == "PERMISSION_DENIED"
    assert not service.called


# ---------------------------------------------------------------------------
# Read-only API key — the classification is load-bearing
# ---------------------------------------------------------------------------


def test_read_only_key_may_call_the_reads_but_not_the_write(
    e2e_tenant, e2e_workspace, e2e_user_member, e2e_api_key_member
) -> None:
    term = _term(e2e_tenant, e2e_workspace, e2e_user_member)
    source = _requirement(e2e_tenant, e2e_workspace)
    read_only_key = _read_only_key(e2e_user_member, e2e_tenant)

    resolved = _dispatch(
        "glossary.reference_resolve",
        {"workspace_id": str(e2e_workspace.id), "text": "x"},
        read_only_key,
    )
    upgraded = _dispatch(
        "glossary.reference_upgrade_to_head",
        {"workspace_id": str(e2e_workspace.id), "text": "x"},
        read_only_key,
    )
    inserted = _dispatch(
        "glossary.reference_insert",
        {
            "workspace_id": str(e2e_workspace.id),
            "source_artifact_id": str(source.artifact_id),
            "global_uuid": str(term.artifact_id),
        },
        read_only_key,
    )

    assert resolved.success, resolved
    assert upgraded.success, upgraded
    assert not inserted.success
    assert inserted.error_code == "PERMISSION_DENIED"
    assert "read-only" in (inserted.message or "").lower()
    assert TraceLink.unscoped.count() == 0
