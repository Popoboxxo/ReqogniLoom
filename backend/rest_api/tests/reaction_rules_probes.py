"""Probes of the reaction rule write contract: perform one write, see the rules act.

``test_reaction_rules_write_contract.py`` looks up a probe per cell and per
writer; a connecting task adds its types here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import pytest
from django.core.management import call_command
from rest_framework.test import APIClient

from application.architecture_service import ArchitectureService
from application.artifact_fields_update import update_artifact_fields
from application.artifact_service import ArtifactService
from application.models import Comment
from application.reaction_rules import writes
from application.reaction_rules.engine import RuleBlocked
from application.requirement_service import RequirementService
from application.risk_service import RiskService
from auth_tenancy.context import AuthContext, AuthMethod
from mcp_server.tests.conftest import _make_api_key
from mcp_server.tool_registry import ToolRegistry
from persistence.artifact_backing import model_for
from persistence.models import (
    Artifact,
    ArtifactVersion,
    ReactionRule,
    TraceLink,
    User,
    Workspace,
)
from persistence.tenancy import TenantContext
from workflow.services import create_default_workflow

Cell = tuple[str, str, str]  # item type, adapter, operation

RULE_NAME = "Four eyes"

_COLLECTIONS = {"Requirement": "requirements", "Risk": "risks"}
_REQUIRED = {
    "Requirement": {},
    "Risk": {"probability": "high", "impact": "low"},
}


@dataclass
class ContractEnv:
    """A workspace with an admin who writes over REST, MCP and the services."""

    workspace: Workspace
    ctx: AuthContext
    client: APIClient
    api_key: str
    monkeypatch: pytest.MonkeyPatch
    _services: dict[str, Any] = field(
        default_factory=lambda: {
            "Requirement": RequirementService(),
            "Risk": RiskService(),
        }
    )

    def service(self, item_type: str) -> Any:
        return self._services[item_type]

    def rule(self, item_type: str, actions: list[dict], *fields: str, **over) -> ReactionRule:
        self.arm()
        return ReactionRule.objects.create(
            **{
                "tenant_id": self.ctx.tenant_id,
                "workspace": self.workspace,
                "key": f"r{ReactionRule.objects.count()}",
                "name": RULE_NAME,
                "item_type": item_type,
                "trigger": {"kind": "attributes_changed", "fields": list(fields)},
                "actions": actions,
                **over,
            }
        )

    def block(self, item_type: str, *fields: str, **over) -> ReactionRule:
        action = {"type": "block", "text": "Not like this"}
        return self.rule(item_type, [action], *fields, **over)

    def item(self, item_type: str, **values) -> Any:
        """An item written through its service, before any rule exists."""
        self.arm()
        create = getattr(self.service(item_type), f"create_{item_type.lower()}")
        return create(
            workspace_id=self.workspace.id,
            ctx=self.ctx,
            **{"title": "Before", **_REQUIRED[item_type], **values},
        )

    def element(self) -> Any:
        self.arm()
        return ArchitectureService().create_architecture_element(
            workspace_id=self.workspace.id, title="Part", ctx=self.ctx
        )

    def rest(self, method: str, path: str, data: dict | None = None) -> Any:
        response = getattr(self.client, method)(f"/api/v1/{path}", data, format="json")
        self.arm()  # the request has cleared the tenant
        return response

    def mcp(self, tool: str, **params) -> Any:
        result = ToolRegistry().dispatch_request(
            tool_name=tool, params=params, api_key=self.api_key
        )
        self.arm()
        return result

    def arm(self) -> None:
        TenantContext.set_tenant(self.ctx.tenant_id)

    def stored(self) -> list:
        """Everything a write could leave behind."""
        self.arm()
        rows: list = []
        for model in (Artifact, model_for("Requirement"), model_for("Risk"), ArtifactVersion):
            rows += model.objects.order_by("pk").values()
        return [*rows, Comment.objects.count()]


@pytest.fixture
def contract_env(authed_client, tenant, workspace, monkeypatch) -> ContractEnv:
    call_command("bootstrap_attribute_definitions", tenant=str(tenant.id))
    TenantContext.set_tenant(tenant.id)
    workspace.preset = {"name": "standard"}  # writes need no change_reason
    workspace.save(update_fields=["preset"])
    presets = dict.fromkeys(_COLLECTIONS, "standard") | {
        "StakeholderNeed": "need_default",
        "ArchitectureElement": "architecture_default",
    }
    for item_type, preset in presets.items():
        create_default_workflow(
            workspace_id=workspace.id,
            preset=preset,
            item_type=item_type,
            tenant_id=tenant.id,
        )
    user = User.objects.get(username="bundleadmin")
    ctx = AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=("admin",),
        auth_method=AuthMethod.BEARER_TOKEN,
        workspace_id=workspace.id,
    )
    return ContractEnv(
        workspace, ctx, authed_client, _make_api_key(user, tenant), monkeypatch
    )


# ---------------------------------------------------------------------------
# Cells
# ---------------------------------------------------------------------------


def _call(env: ContractEnv, cell: Cell, item: Any, values: dict[str, Any]) -> tuple[bool, Any]:
    """Perform the cell's write; return (succeeded, error code)."""
    item_type, adapter, operation = cell
    if operation == "create":
        values = {
            "workspace_id": str(env.workspace.id),
            **_REQUIRED[item_type],
            **values,
        }
    if adapter == "mcp":
        verb = "outdate" if operation == "delete" else operation
        target = {} if item is None else {"id": str(item.id)}
        result = env.mcp(f"{item_type.lower()}.{verb}", **target, **values)
        return result.success, (result.error_code, result.details)
    method = {"create": "post", "update": "patch", "delete": "delete"}[operation]
    path = _COLLECTIONS[item_type] + "/" + ("" if item is None else f"{item.id}/")
    response = env.rest(method, path, values)
    if response.status_code < 300:
        return True, None
    assert response.status_code == 400, response.content
    error = response.json()["error"]
    return False, (error["code"], error["details"])


def _blocks(cell: Cell) -> Callable[[ContractEnv], None]:
    def probe(env: ContractEnv) -> None:
        item_type, _, operation = cell
        item = None if operation == "create" else env.item(item_type)
        rule = env.block(item_type, "title")
        before = env.stored()
        succeeded, error = _call(env, cell, item, {"title": "After"})
        assert not succeeded
        assert error == ("RULE_BLOCKED", {"rule_name": RULE_NAME})
        assert env.stored() == before
        rule.delete()  # it was the rule, not the call, that failed
        succeeded, error = _call(env, cell, item, {"title": "After"})
        assert succeeded, error

    return probe


def _calls_the_hook(cell: Cell) -> Callable[[ContractEnv], None]:
    def probe(env: ContractEnv) -> None:
        item = env.item(cell[0])
        seen = watch_deletes(env, item)
        succeeded, error = _call(env, cell, item, {})
        assert succeeded, error
        assert seen == [(item.artifact_id, 1, "active")]
        assert Artifact.objects.get(id=item.artifact_id).lifecycle_status == "outdated"

    return probe


def watch_deletes(env: ContractEnv, item: Any) -> list[tuple[UUID, int, str]]:
    """Link *item* and record what the delete hook still finds of it."""
    other = env.item("Requirement", title="Neighbour")
    TraceLink.objects.create(
        tenant_id=env.ctx.tenant_id,
        source_id=item.artifact_id,
        target_id=other.artifact_id,
        link_type="mitigates",
    )
    seen: list[tuple[UUID, int, str]] = []

    def hook(ctx: AuthContext, artifact_id: UUID) -> None:
        links = TraceLink.objects.filter(source_id=artifact_id).count()
        status = Artifact.objects.get(id=artifact_id).lifecycle_status
        seen.append((artifact_id, links, status))

    env.monkeypatch.setattr(writes, "_delete_hook", hook)
    return seen


CELL_PROBES: dict[Cell, Callable[[ContractEnv], None]] = {
    (item_type, adapter, operation): (
        _calls_the_hook if operation == "delete" else _blocks
    )((item_type, adapter, operation))
    for item_type in _COLLECTIONS
    for adapter in ("rest", "mcp")
    for operation in ("create", "update", "delete")
}


# ---------------------------------------------------------------------------
# Writers
# ---------------------------------------------------------------------------


def _refused(
    item_type: str, trigger: str, call: Callable[[ContractEnv, Any], Any], **values
) -> Callable[[ContractEnv], None]:
    """*call* changes *trigger* of an item; a ``block`` rule undoes all of it."""

    def probe(env: ContractEnv) -> None:
        item = env.item(item_type, **values)
        env.block(item_type, trigger)
        before = env.stored()
        with pytest.raises(RuleBlocked, match=RULE_NAME):
            call(env, item)
        assert env.stored() == before

    return probe


def _refused_system_field(adapter: str) -> Callable[[ContractEnv], None]:
    def probe(env: ContractEnv) -> None:
        cell = ("Requirement", adapter, "update")
        item = env.item("Requirement")
        env.block("Requirement", "priority")
        before = env.stored()
        # The typed service has saved the title by the time the rule refuses.
        succeeded, error = _call(env, cell, item, {"title": "After", "priority": "high"})
        assert not succeeded
        assert error == ("RULE_BLOCKED", {"rule_name": RULE_NAME})
        assert env.stored() == before

    return probe


def _requirement(method: str, *args, **kwargs) -> Callable[[ContractEnv, Any], Any]:
    return lambda env, item: getattr(env.service("Requirement"), method)(
        item.id, env.ctx, *args, **kwargs
    )


def _new_artifact(env: ContractEnv, custom_fields: dict | None) -> Artifact:
    return ArtifactService().create_artifact(
        env.workspace.id, "Requirement", env.ctx, custom_fields=custom_fields
    )


def _refused_parent(env: ContractEnv) -> None:
    parent = env.item("Requirement", title="Parent")
    move = _requirement("update_requirement", parent_id=parent.artifact_id)
    _refused("Requirement", "parent", move)(env)


_REQUIREMENTS = "application/requirement_service.py::RequirementService"

WRITER_PROBES: dict[str, Callable[[ContractEnv], None]] = {
    "application/artifact_fields_update.py::update_artifact_fields": _refused(
        "Requirement",
        "priority",
        lambda env, item: update_artifact_fields(
            env.ctx,
            "Requirement",
            item.artifact_id,
            {"title": "After", "priority": "high"},
            expected_version=item.version,
        ),
    ),
    "application/artifact_service.py::ArtifactService.create_artifact": _refused(
        "Requirement", "extra", lambda env, item: _new_artifact(env, {"extra": "1"})
    ),
    "application/artifact_service.py::ArtifactService.update_artifact": _refused(
        "Requirement",
        "extra",
        lambda env, item: ArtifactService().update_artifact(
            item.artifact_id, env.ctx, custom_fields={"extra": "1"}
        ),
    ),
    f"{_REQUIREMENTS}.create_requirement": _refused(
        "Requirement", "title", lambda env, item: env.item("Requirement", title="New")
    ),
    f"{_REQUIREMENTS}._persist_requirement_update": _refused(
        "Requirement", "title", _requirement("update_requirement", title="After")
    ),
    f"{_REQUIREMENTS}._apply_custom_fields_update": _refused(
        "Requirement",
        "extra",
        _requirement("update_requirement", custom_fields={"extra": "1"}),
    ),
    f"{_REQUIREMENTS}._apply_parent_update": _refused_parent,
    f"{_REQUIREMENTS}.set_acceptance_criteria": _refused(
        "Requirement",
        "acceptance_criteria",
        _requirement("set_acceptance_criteria", [{"text": "It works", "fulfilled": False}]),
    ),
    f"{_REQUIREMENTS}.update_acceptance_criterion": _refused(
        "Requirement",
        "acceptance_criteria",
        _requirement("update_acceptance_criterion", 0, text="It works well"),
        acceptance_criteria="It works",
    ),
    f"{_REQUIREMENTS}.set_manual_level": _refused(
        "Requirement", "level", _requirement("set_manual_level", 3)
    ),
    "application/risk_service.py::RiskService.create_risk": _refused(
        "Risk", "title", lambda env, item: env.item("Risk", title="New")
    ),
    "application/risk_service.py::RiskService.update_risk": _refused(
        "Risk",
        "title",
        lambda env, item: env.service("Risk").update_risk(item.id, env.ctx, title="After"),
    ),
    "rest_api/views_common.py::BaseEntityViewSet._apply_artifact_system_fields": (
        _refused_system_field("rest")
    ),
    "mcp_server/tools/system_fields.py::apply_system_fields": _refused_system_field("mcp"),
}
