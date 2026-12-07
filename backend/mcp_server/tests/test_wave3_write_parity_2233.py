"""Wave-3 REST⇄MCP write parity (#2214): make the OPEN bucket empty.

Wave 2 left 26 write operations with no classification. This wave resolves all
26 and pins each decision so the four different treatments cannot silently
drift apart again:

1. **Unpublished 405 stubs** (7 operations) — ``MainGoal`` PATCH/DELETE on both
   router prefixes, ``Comment`` PATCH, and ``MainGoal``'s structurally dead
   ``reactivate``. The routes still answer their documented status at runtime;
   they are simply no longer *published* as write capabilities (#2298 pattern).
2. **New write tools** (8 operations) — the six workspace-configuration writes
   and the two accept halves of the AI previews.
3. **Read capabilities behind a write verb** (8 operations) — the capability
   persists (next to) nothing, the MCP twin is READ-classified, and renaming the
   published route would be a breaking change. Recorded in
   ``REST_WRITE_ONLY_BY_DESIGN`` with the evidence line for each.
4. **Baseline refusals + the irreversible purge** (3 operations) — same bucket,
   with the reason being impossibility (405/403 stubs) or non-reversibility
   (a purge destroys an append-only governance artifact).

The module also pins the halves the parity claim depends on: the tools are live
and write-classified, their workspace fence actually refuses a foreign target
before the handler runs, and every new audit op is declared in
``AuditEntry.OP_CHOICES`` (an undeclared op silently writes zero rows).
"""
from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import patch

import pytest

from audit.models import AuditEntry
from auth_tenancy.services.authorization import Operation
from mcp_server.management.commands.export_tool_manifest import build_manifest
from mcp_server.tests.entity_surface_matrix import (
    TOOL_REST_TWINS,
    load_operations_manifest,
    rest_write_only_keys,
)
from mcp_server.tool_registry import ToolRegistry, _READ_ONLY_TOOL_NAMES
from mcp_server.workspace_scope import _TOOL_TARGETS

pytestmark = pytest.mark.django_db


#: The eight tools this wave adds, one place so the counts are explicit.
NEW_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "needs.accept_derived_requirements",
        "requirement.accept_decomposition",
        "workspace.context_graph_settings",
        "workspace.rebuild_context_graph",
        "workspace.set_preset",
        "workspace.set_review_policy",
        "workspace.set_tiers",
        "workspace.update",
    }
)

#: Operations whose route was *unpublished* because the verb has no capability
#: behind it. Both router prefixes of ``MainGoal`` are listed.
UNPUBLISHED_405_STUBS: frozenset[tuple[str, str]] = frozenset(
    {
        ("PATCH", "/api/v1/comments/{id}/"),
        ("PATCH", "/api/v1/main-goals/{id}/"),
        ("DELETE", "/api/v1/main-goals/{id}/"),
        ("PATCH", "/api/v1/maingoals/{id}/"),
        ("DELETE", "/api/v1/maingoals/{id}/"),
        ("POST", "/api/v1/main-goals/{id}/reactivate/"),
        ("POST", "/api/v1/maingoals/{id}/reactivate/"),
    }
)

#: Operations recorded REST-only with the read-semantics / impossibility reason.
REST_ONLY_WAVE3: frozenset[str] = frozenset(
    {
        "POST /api/v1/filters/validate/",
        "POST /api/v1/workspaces/{workspace_id}/audit/ai-review/",
        "POST /api/v1/glossary/references/resolve/",
        "POST /api/v1/glossary/references/upgrade-to-head/",
        "POST /api/v1/prompt-templates/slots/{name}/review/",
        "POST /api/v1/prompt-templates/slots/{name}/validate/",
        "POST /api/v1/prompt-templates/slots/{name}/render-preview/",
        "POST /api/v1/documents/projection-status/",
        "PATCH /api/v1/baselines/{id}/",
        "DELETE /api/v1/baselines/{id}/",
        "DELETE /api/v1/baselines/{id}/purge/",
    }
)

#: The read tools that legitimately name one of the read-semantics write verbs.
READ_TWINS_OF_WRITE_VERBS: frozenset[str] = frozenset(
    {
        "audit.ai_review",
        "document.projection_status",
        "glossary.reference_resolve",
        "glossary.reference_upgrade_to_head",
        "prompt_template.render_preview",
        "prompt_template.review",
        "prompt_template.validate",
    }
)

#: The six workspace tools are ADMIN tier; the two accept tools are content
#: writes (AUTHOR).
ADMIN_TIER_TOOLS: frozenset[str] = frozenset(
    name for name in NEW_WRITE_TOOLS if name.startswith("workspace.")
)
AUTHOR_TIER_TOOLS: frozenset[str] = NEW_WRITE_TOOLS - ADMIN_TIER_TOOLS

#: Audit ops this wave declares.
NEW_AUDIT_OPS: frozenset[str] = frozenset(
    {
        "workspace.update",
        "workspace.set_preset",
        "workspace.set_tiers",
        "workspace.set_review_policy",
        "workspace.context_graph_settings",
        "workspace.context_graph_rebuild",
    }
)


def _live() -> dict[str, dict[str, Any]]:
    return {tool["name"]: tool for tool in build_manifest()["tools"]}


@pytest.fixture
def foreign_workspace(e2e_tenant, e2e_preset):
    """A second workspace in the tenant that ``e2e_user_member`` has NO role in.

    A random UUID is not enough for this fence: the dispatcher resolves no row,
    falls through to the service, and the service answers NOT_FOUND — which
    would prove nothing about the RBAC gate. A real sibling workspace with no
    role for the caller is the case the gate exists for.
    """
    from link_types.workspace_store import provision_workspace_link_types
    from persistence.middleware import clear_request_tenant, set_request_tenant
    from persistence.models import Workspace
    from presets.models import WorkspacePresetConfig

    set_request_tenant(e2e_tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=e2e_tenant,
            name="Foreign Workspace",
            is_active=True,
            preset=e2e_preset,
        )
        provision_workspace_link_types(
            workspace_id=workspace.id, tenant_id=e2e_tenant.id
        )
    finally:
        clear_request_tenant()
    WorkspacePresetConfig.unscoped.create(
        tenant=e2e_tenant,
        workspace=workspace,
        active_tier="extended",
        terminology_profile="dev_mode",
        downgrade_policy="allow",
    )
    return workspace


@pytest.fixture(autouse=True)
def _roles(e2e_userrole_admin, e2e_userrole_member, e2e_userrole_viewer):
    """Materialise the workspace roles the dispatcher's gate resolves."""
    return None


# ---------------------------------------------------------------------------
# Surface
# ---------------------------------------------------------------------------


def test_every_new_tool_is_live_write_classified_and_mapped() -> None:
    live = _live()
    missing = sorted(NEW_WRITE_TOOLS - set(live))
    assert not missing, f"wave-3 tools are not published: {missing}"

    not_write = sorted(name for name in NEW_WRITE_TOOLS if not live[name]["is_write"])
    assert not not_write, f"wave-3 tools must be writes: {not_write}"

    assert not (NEW_WRITE_TOOLS & _READ_ONLY_TOOL_NAMES), (
        "a wave-3 write tool is also on the read allowlist"
    )

    unmapped = sorted(name for name in NEW_WRITE_TOOLS if not TOOL_REST_TWINS.get(name))
    assert not unmapped, (
        f"tools without a TOOL_REST_TWINS entry: {unmapped} — the write ratchet "
        "cannot claim their route"
    )


def test_the_open_write_bucket_is_empty() -> None:
    """The whole point of the wave: every write operation is classified."""
    inventory = load_operations_manifest()
    writes = {
        operation
        for operation in inventory
        if operation[0] in ("POST", "PUT", "PATCH", "DELETE")
    }
    live = _live()
    mapped = {
        operation
        for tool, operations in TOOL_REST_TWINS.items()
        if live.get(tool, {}).get("is_write")
        for operation in operations
    }
    rest_only = {
        (key.split(" ", 1)[0], key.split(" ", 1)[1])
        for key in rest_write_only_keys()
    }

    unclassified = sorted(writes - mapped - rest_only)
    assert not unclassified, (
        "write operations in no bucket (they would be OPEN work):\n  "
        + "\n  ".join(f"{method} {path}" for method, path in unclassified)
    )


@pytest.mark.parametrize("operation", sorted(UNPUBLISHED_405_STUBS))
def test_a_refusal_route_is_not_published(operation: tuple[str, str]) -> None:
    """A verb with no capability behind it must not be in the schema."""
    assert operation not in load_operations_manifest(), (
        f"{operation[0]} {operation[1]} is published again. It is a deliberate "
        "405/400 refusal (MainGoal is an immutable version chain, comments are "
        "immutable, a MainGoal can never become 'outdated'), so the OpenAPI "
        "contract must exclude it via @extend_schema(exclude=True) on the view "
        "method — not document a contract no client can satisfy."
    )


@pytest.mark.parametrize("key", sorted(REST_ONLY_WAVE3))
def test_rest_only_entry_carries_a_reason(key: str) -> None:
    assert key in rest_write_only_keys(), (
        f"{key} is no longer declared REST_WRITE_ONLY_BY_DESIGN; it would fall "
        "back into the OPEN bucket the parity ratchet fails on."
    )


@pytest.mark.parametrize("tool", sorted(READ_TWINS_OF_WRITE_VERBS))
def test_read_twin_is_still_read_classified(tool: str) -> None:
    """The REST-only reason rests on these staying READ tools."""
    live = _live()
    assert tool in live, f"{tool} disappeared from the catalogue"
    assert not live[tool]["is_write"], (
        f"{tool} is now write-classified — either it gained a mutation (then "
        "the REST-only entry is wrong) or the read allowlist drifted."
    )
    assert ToolRegistry()._required_scope_operation(tool) is Operation.READ


# ---------------------------------------------------------------------------
# RBAC tier
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool", sorted(ADMIN_TIER_TOOLS))
def test_workspace_config_tool_is_admin_tier(tool: str) -> None:
    assert (
        ToolRegistry()._required_scope_operation(tool) is Operation.WORKSPACE_CONFIG
    ), f"{tool} must require the ADMIN-tier API key (governance namespace)"


@pytest.mark.parametrize("tool", sorted(AUTHOR_TIER_TOOLS))
def test_accept_tool_is_author_tier(tool: str) -> None:
    assert ToolRegistry()._required_scope_operation(tool) is Operation.WRITE, (
        f"{tool} is a content write (AUTHOR tier), not governance"
    )


# ---------------------------------------------------------------------------
# Scoping declarations
# ---------------------------------------------------------------------------

#: The two accept tools name their source entity by id, so the gate must resolve
#: the owning workspace from it instead of falling back to tenant-wide roles.
ID_TARGETED: dict[str, tuple[str, str, dict[str, Any], tuple[str, str]]] = {
    "needs.accept_derived_requirements": (
        "mcp_server.tools.needs",
        "StakeholderNeedsToolGroup",
        {"id": str(uuid.uuid4()), "drafts": [{"title": "d"}]},
        ("id", "need"),
    ),
    "requirement.accept_decomposition": (
        "mcp_server.tools.requirements",
        "RequirementsToolGroup",
        {"id": str(uuid.uuid4()), "drafts": [{"title": "d"}]},
        ("id", "requirement"),
    ),
}

#: The workspace tools take a required ``workspace_id``; the dispatcher narrows
#: the caller's roles to it (mechanism 1 of the scope contract). The value is
#: substituted from the ``foreign_workspace`` fixture in the fence test.
WORKSPACE_ID_PARAMS: dict[str, dict[str, Any]] = {
    "workspace.update": {"name": "renamed"},
    "workspace.set_preset": {"preset": "minimal"},
    "workspace.set_tiers": {"tiers": []},
    "workspace.set_review_policy": {"mode": "review_all", "min_confidence": 0.5},
    "workspace.context_graph_settings": {"enabled": True},
    "workspace.rebuild_context_graph": {},
}


@pytest.mark.parametrize("tool", sorted(ID_TARGETED))
def test_id_targeted_write_declares_its_scope_target(tool: str) -> None:
    expected = ID_TARGETED[tool][3]
    assert _TOOL_TARGETS.get(tool) is not None, (
        f"{tool} names its target by id but has no _TOOL_TARGETS entry; the "
        "gate would fall back to the caller's tenant-wide role union"
    )
    assert expected in _TOOL_TARGETS[tool]


@pytest.mark.parametrize("tool", sorted(WORKSPACE_ID_PARAMS))
def test_workspace_tool_requires_workspace_id(tool: str) -> None:
    live = _live()
    schema = live[tool]["inputSchema"]
    assert "workspace_id" in schema.get("required", []), (
        f"{tool} must REQUIRE workspace_id so the dispatcher narrows roles to it"
    )


# ---------------------------------------------------------------------------
# Foreign-workspace fence — the handler is never reached
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool", sorted(ID_TARGETED))
def test_foreign_workspace_denied_and_handler_not_called(
    tool: str,
    e2e_tenant,
    e2e_workspace,
    e2e_api_key_member: str,
) -> None:
    module_name, class_name, params, _target = ID_TARGETED[tool]
    module = __import__(module_name, fromlist=[class_name])
    group_class = getattr(module, class_name)
    handler_name = {
        "needs.accept_derived_requirements": "_handle_accept_derived_requirements",
        "requirement.accept_decomposition": "_handle_accept_decomposition",
    }[tool]

    with patch(
        "mcp_server.workspace_scope.resolve_owning_workspace_id",
        return_value=uuid.uuid4(),
    ), patch.object(group_class, handler_name, autospec=True) as handler:
        result = ToolRegistry().dispatch_request(
            tool_name=tool, params=params, api_key=e2e_api_key_member
        )

    assert not result.success, f"{tool} accepted a foreign-workspace target"
    assert result.error_code in {"PERMISSION_DENIED", "NOT_FOUND"}, (
        f"{tool} answered {result.error_code}: {result.message}"
    )
    assert not handler.called, (
        f"{tool}'s handler ran although the workspace fence should have refused"
    )


@pytest.mark.parametrize("tool", sorted(WORKSPACE_ID_PARAMS))
def test_foreign_workspace_id_denied_for_config_writes(
    tool: str,
    e2e_tenant,
    e2e_workspace,
    foreign_workspace,
    e2e_api_key_member: str,
) -> None:
    """An ADMIN-tier key still needs a role in the workspace it names."""
    params = {"workspace_id": str(foreign_workspace.id), **WORKSPACE_ID_PARAMS[tool]}
    result = ToolRegistry().dispatch_request(
        tool_name=tool, params=params, api_key=e2e_api_key_member
    )
    assert not result.success, f"{tool} accepted a workspace outside any role"
    assert result.error_code == "PERMISSION_DENIED", (
        f"{tool} answered {result.error_code}: {result.message}"
    )


# ---------------------------------------------------------------------------
# Audit vocabulary (#539 failure mode: an undeclared op writes zero rows)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("op", sorted(NEW_AUDIT_OPS))
def test_new_audit_op_is_declared(op: str) -> None:
    declared = {choice for choice, _label in AuditEntry.OP_CHOICES}
    assert op in declared, (
        f"audit op {op!r} is not in AuditEntry.OP_CHOICES — write_mcp_audit "
        "would swallow the ValidationError and write no audit row at all"
    )
    assert len(op) <= AuditEntry._meta.get_field("op").max_length, (
        f"audit op {op!r} exceeds the varchar(32) op column"
    )


# ---------------------------------------------------------------------------
# Handler contract — the service is reached, with the right arguments
#
# The surface/scoping half above proves a tool *exists*; these prove it *works*.
# The underlying Layer-2 callable is patched, so what is asserted is exactly the
# handler's contract: parameter handling, the service it delegates to, the
# response envelope and the audit op (same shape as
# test_wave2_write_handlers_2233.py).
# ---------------------------------------------------------------------------


def _admin_context():
    from auth_tenancy.context import AuthContext, AuthMethod

    return AuthContext(
        user_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        active_roles=("admin",),
        auth_method=AuthMethod.BEARER_TOKEN,
        actor_type="agent",
    )


def _workspace_row(**overrides):
    from types import SimpleNamespace

    base = {
        "id": uuid.uuid4(),
        "name": "WS",
        "description": "",
        "is_active": True,
        "closed_at": None,
        "closed_by_id": None,
        "version": 3,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _admin_group(service):
    from mcp_server.tools.admin import AdminToolGroup

    return AdminToolGroup(service=service, cross_cutting=object())


def test_workspace_update_forwards_only_supplied_fields() -> None:
    from unittest.mock import MagicMock, patch

    service = MagicMock()
    service.update_metadata.return_value = _workspace_row(name="renamed")
    workspace_id = uuid.uuid4()

    with patch("mcp_server.tools.admin.write_mcp_audit") as audit:
        result = _admin_group(service).execute_tool(
            "workspace.update",
            {
                "workspace_id": str(workspace_id),
                "name": "renamed",
                "expected_version": 3,
            },
            _admin_context(),
            api_key="reqlo_test",
        )

    assert result.success, result.message
    _args, kwargs = service.update_metadata.call_args
    assert kwargs["name"] == "renamed"
    assert kwargs["expected_version"] == 3
    # PATCH semantics: an omitted field must not be forwarded as None.
    assert "description" not in kwargs
    assert "terminology_profile" not in kwargs
    assert "goals_enabled" not in kwargs
    audit.assert_called_once()
    assert audit.call_args.kwargs["operation"] == "workspace.update"
    assert audit.call_args.kwargs["fail_closed"] is True


def test_workspace_set_preset_switches_the_tier() -> None:
    from unittest.mock import MagicMock, patch

    service = MagicMock()
    workspace_id = uuid.uuid4()

    with patch("mcp_server.tools.admin.write_mcp_audit") as audit:
        result = _admin_group(service).execute_tool(
            "workspace.set_preset",
            {"workspace_id": str(workspace_id), "preset": {"tier": "minimal"}},
            _admin_context(),
            api_key="reqlo_test",
        )

    assert result.success, result.message
    args, _kwargs = service.switch_preset_tier.call_args
    assert args[1] == workspace_id
    assert args[2] == "minimal"
    assert result.data == {"workspace_id": str(workspace_id), "preset": "minimal"}
    assert audit.call_args.kwargs["operation"] == "workspace.set_preset"


def test_workspace_set_tiers_replaces_the_ladder() -> None:
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch

    entry = SimpleNamespace(
        tier_key="t1", name="Tier 1", position=0, rule=None, from_end=False
    )
    with patch(
        "application.tier_ladder_service.TierLadderService"
    ) as ladder_cls, patch("mcp_server.tools.admin.write_mcp_audit") as audit:
        ladder_cls.return_value.replace.return_value = [entry]
        result = _admin_group(MagicMock()).execute_tool(
            "workspace.set_tiers",
            {"workspace_id": str(uuid.uuid4()), "tiers": [{"tier_key": "t1"}]},
            _admin_context(),
            api_key="reqlo_test",
        )

    assert result.success, result.message
    assert result.data["tiers"][0]["tier_key"] == "t1"
    assert result.data["tiers"][0]["level"] == 1
    assert audit.call_args.kwargs["operation"] == "workspace.set_tiers"


def test_workspace_set_review_policy_requires_the_admin_role() -> None:
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch

    policy = SimpleNamespace(mode="review_all", min_confidence=0.5)
    params = {
        "workspace_id": str(uuid.uuid4()),
        "mode": "review_all",
        "min_confidence": 0.5,
    }
    with patch(
        "application.settings_service.SettingsService"
    ) as settings_cls, patch("mcp_server.tools.admin.write_mcp_audit") as audit:
        settings_cls.return_value.update_review_policy.return_value = policy
        result = _admin_group(MagicMock()).execute_tool(
            "workspace.set_review_policy", params, _admin_context(), api_key="reqlo_test"
        )
        admin_result = result

    assert admin_result.success, admin_result.message
    assert admin_result.data == {"mode": "review_all", "min_confidence": 0.5}
    assert audit.call_args.kwargs["operation"] == "workspace.set_review_policy"

    # A non-admin is refused before the service is called.
    from auth_tenancy.context import AuthContext, AuthMethod

    non_admin = AuthContext(
        user_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        active_roles=("editor",),
        auth_method=AuthMethod.BEARER_TOKEN,
        actor_type="agent",
    )
    result = _admin_group(MagicMock()).execute_tool(
        "workspace.set_review_policy", params, non_admin, api_key="reqlo_test"
    )
    assert not result.success
    assert result.error_code == "PERMISSION_DENIED"


def test_context_graph_settings_and_rebuild() -> None:
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch

    dto = SimpleNamespace(
        enabled=True,
        enabled_generators=["glossary"],
        provider="embedded",
        last_projected_at=None,
        last_refresh_at=None,
        last_error="",
        node_count=2,
        edge_count=1,
    )
    workspace_id = uuid.uuid4()

    with patch(
        "application.context_service.update_settings", return_value=dto
    ) as update_settings, patch("mcp_server.tools.admin.write_mcp_audit") as audit:
        result = _admin_group(MagicMock()).execute_tool(
            "workspace.context_graph_settings",
            {"workspace_id": str(workspace_id), "enabled": True, "enabled_generators": []},
            _admin_context(),
            api_key="reqlo_test",
        )

    assert result.success, result.message
    assert result.data["enabled"] is True
    # An explicit empty list is forwarded as [] (REST parity), not as None.
    assert update_settings.call_args.kwargs["enabled_generators"] == []
    assert audit.call_args.kwargs["operation"] == "workspace.context_graph_settings"

    with patch(
        "application.context_service.trigger_manual_rebuild"
    ) as rebuild, patch("mcp_server.tools.admin.write_mcp_audit"):
        result = _admin_group(MagicMock()).execute_tool(
            "workspace.rebuild_context_graph",
            {"workspace_id": str(workspace_id)},
            _admin_context(),
            api_key="reqlo_test",
        )

    assert result.success, result.message
    assert result.data == {"status": "queued"}
    rebuild.assert_called_once()


def test_needs_accept_derived_requirements_persists_the_drafts() -> None:
    from unittest.mock import MagicMock, patch

    service = MagicMock()
    created = {"id": str(uuid.uuid4()), "trace_link_id": str(uuid.uuid4())}
    service.persist_derived_requirements.return_value = {
        "created": [created],
        "count": 1,
        "proposal": {"is_proposal": True},
    }
    from mcp_server.tools.needs import StakeholderNeedsToolGroup

    group = StakeholderNeedsToolGroup(ai_derivation_service=service)
    need_id = uuid.uuid4()
    drafts = [{"title": "R1", "description": "d", "rationale": "r"}]

    with patch(
        "mcp_server.tools.needs.write_accepted_draft_audits"
    ) as audit:
        result = group.execute_tool(
            "needs.accept_derived_requirements",
            {"id": str(need_id), "drafts": drafts},
            _admin_context(),
            api_key="reqlo_test",
        )

    assert result.success, result.message
    service.persist_derived_requirements.assert_called_once()
    args, kwargs = service.persist_derived_requirements.call_args
    assert kwargs["need_id"] == need_id
    assert kwargs["drafts"] == drafts
    assert result.data["count"] == 1
    assert audit.call_args.kwargs["tool_name"] == "needs.accept_derived_requirements"


def test_accept_tools_reject_undeclared_draft_keys() -> None:
    from unittest.mock import MagicMock

    from mcp_server.tools.needs import StakeholderNeedsToolGroup

    group = StakeholderNeedsToolGroup(ai_derivation_service=MagicMock())
    result = group.execute_tool(
        "needs.accept_derived_requirements",
        {"id": str(uuid.uuid4()), "drafts": [{"title": "x", "status": "approved"}]},
        _admin_context(),
        api_key="reqlo_test",
    )
    assert not result.success
    assert result.error_code == "VALIDATION_ERROR"
    assert "status" in result.message


def test_requirement_accept_decomposition_persists_the_drafts() -> None:
    from unittest.mock import MagicMock, patch

    service = MagicMock()
    service.persist_decomposed_requirements.return_value = {
        "created": [{"id": str(uuid.uuid4()), "trace_link_id": str(uuid.uuid4())}],
        "count": 1,
        "proposal": {"is_proposal": True},
    }
    from mcp_server.tools.requirements import RequirementsToolGroup

    group = RequirementsToolGroup(service=MagicMock())
    requirement_id = uuid.uuid4()

    with patch(
        "application.ai_derivation_service.AiDerivationService", return_value=service
    ), patch("mcp_server.tools.requirements.write_accepted_draft_audits") as audit:
        result = group.execute_tool(
            "requirement.accept_decomposition",
            {"id": str(requirement_id), "drafts": [{"title": "child"}]},
            _admin_context(),
            api_key="reqlo_test",
        )

    assert result.success, result.message
    assert service.persist_decomposed_requirements.call_args.kwargs[
        "requirement_id"
    ] == requirement_id
    assert result.data["count"] == 1
    assert (
        audit.call_args.kwargs["tool_name"] == "requirement.accept_decomposition"
    )


# ---------------------------------------------------------------------------
# End-to-end: the real service path, not a double
#
# The contract tests above patch Layer 2. These two run the whole vertical slice
# — dispatcher -> RBAC/fence -> handler -> application service -> database — so
# "the tool persists what REST persists" is observed, not inferred.
# ---------------------------------------------------------------------------


def _provision_requirement_workflow(workspace, tenant) -> None:
    """Materialise the workspace's preset-default Requirement workflow.

    The accept contract refuses rather than silently downgrading when the
    workspace cannot express ``proposed`` (#1089), so the happy path needs a
    definition. ``initialize_definition`` is idempotent and needs an active
    tenant context for its store lookup.
    """
    from persistence.middleware import clear_request_tenant, set_request_tenant
    from workflow.services import initialize_definition

    set_request_tenant(tenant.id)
    try:
        initialize_definition(workspace.id, "Requirement", tenant_id=tenant.id)
    finally:
        clear_request_tenant()


def test_accept_derived_requirements_creates_linked_requirements(
    e2e_tenant,
    e2e_workspace,
    e2e_api_key_admin: str,
) -> None:
    _provision_requirement_workflow(e2e_workspace, e2e_tenant)

    registry = ToolRegistry()
    created_need = registry.dispatch_request(
        tool_name="needs.create",
        params={"workspace_id": str(e2e_workspace.id), "title": "Need A"},
        api_key=e2e_api_key_admin,
    )
    assert created_need.success, created_need.message
    need_id = created_need.data["need"]["id"]

    result = registry.dispatch_request(
        tool_name="needs.accept_derived_requirements",
        params={
            "id": need_id,
            "drafts": [{"title": "Derived R1", "description": "from the need"}],
        },
        api_key=e2e_api_key_admin,
    )
    assert result.success, result.message
    assert result.data["count"] == 1

    requirement_id = result.data["created"][0]["id"]
    # The created row is a real Requirement in the need's workspace.
    from persistence.models import Requirement

    row = Requirement.unscoped.get(id=uuid.UUID(requirement_id))
    assert row.workspace_id == e2e_workspace.id
    assert row.title == "Derived R1"
    # ... and it is linked back to the need with a derives-from link.
    assert result.data["created"][0]["trace_link_id"]


def test_accept_decomposition_creates_a_child_requirement(
    e2e_tenant,
    e2e_workspace,
    e2e_api_key_admin: str,
) -> None:
    from persistence.models import Requirement

    _provision_requirement_workflow(e2e_workspace, e2e_tenant)

    registry = ToolRegistry()
    parent = registry.dispatch_request(
        tool_name="requirement.create",
        params={"workspace_id": str(e2e_workspace.id), "title": "Parent"},
        api_key=e2e_api_key_admin,
    )
    assert parent.success, parent.message
    parent_id = parent.data["requirement"]["id"]

    result = registry.dispatch_request(
        tool_name="requirement.accept_decomposition",
        params={"id": parent_id, "drafts": [{"title": "Child"}]},
        api_key=e2e_api_key_admin,
    )
    assert result.success, result.message
    assert result.data["count"] == 1

    child = Requirement.unscoped.get(id=uuid.UUID(result.data["created"][0]["id"]))
    assert child.workspace_id == e2e_workspace.id
    assert child.title == "Child"
