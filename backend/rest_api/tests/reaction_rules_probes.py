"""Probes of the reaction rule write contract: perform one write, see the rules act.

``test_reaction_rules_write_contract.py`` looks up a probe per cell and per
writer; a connecting task adds its types here.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import pytest
from django.core.management import call_command
from rest_framework.test import APIClient

from application.adr_service import AdrService
from application.architecture_service import ArchitectureService
from application.artifact_fields_update import update_artifact_fields
from application.artifact_service import ArtifactService
from application.change_request_service import ChangeRequestService
from application.document_service import DocumentService
from application.glossary_service import GlossaryService
from application.goal_service import GoalService
from application.interview_artifact_adapters import _stakeholder_need
from application.issue_service import IssueService
from application.main_goal_service import MainGoalService
from application.models import Comment
from application.reaction_rules import writes
from application.reaction_rules.engine import RuleBlocked
from application.requirement_service import RequirementService
from application.risk_service import RiskService
from application.stakeholder_need_service import StakeholderNeedService
from application.test_plan_service import TestPlanService
from application.test_service import EXECUTION_STATUS_FIELD, TestService
from application.work_item_service import WorkItemService
from auth_tenancy.context import AuthContext, AuthMethod
from diagram.services import create_diagram, update_diagram
from icd.icd_manager import IcdCreateDTO, IcdUpdateDTO
from icd.services import create_icd, update_icd
from mcp_server.tests.conftest import _make_api_key
from mcp_server.tool_registry import ToolRegistry
from persistence.artifact_backing import model_for
from persistence.models import (
    Artifact,
    ArtifactVersion,
    Document,
    ReactionRule,
    TraceLink,
    User,
    WorkItem,
    Workspace,
)
from persistence.tenancy import TenantContext
from workflow import state_reader
from workflow.services import (
    create_default_workflow,
    get_available_transitions,
    initial_state_for,
    outdate,
)

Cell = tuple[str, str, str]  # item type, adapter, operation

RULE_NAME = "Four eyes"

_MERMAID = "flowchart TD\n  A --> B"


def rest_collection(basename: str) -> str:
    """Collection segment of a registered DRF route.

    ``rest_api.urls.router`` is the single source of the registered collection
    paths, so neither this module nor its contract test hardcodes a plural
    collection name (a bare plural literal reads like a retired link type to
    the link-type consumer scan).
    """
    from rest_api.urls import router

    return next(
        prefix for prefix, _viewset, name in router.registry if name == basename
    )


@dataclass(frozen=True)
class _Spec:
    """How one item type is created and changed.

    ``basename`` names its DRF route (the collection path is resolved from the
    router); ``trigger`` names what triggers its rule.
    """

    basename: str
    tool: str
    preset: str
    trigger: str = "title"
    #: Values a create needs; ``{n}`` is replaced by a running number.
    required: dict[str, Any] = field(default_factory=dict)
    before: str = "Before"
    after: str = "After"


SPECS: dict[str, _Spec] = {
    "Requirement": _Spec("requirement", "requirement", "standard"),
    "Risk": _Spec(
        "risk", "risk", "standard", required={"probability": "high", "impact": "low"}
    ),
    "StakeholderNeed": _Spec("need", "needs", "need_default"),
    "ArchitectureElement": _Spec(
        "architecture", "architecture", "architecture_default"
    ),
    "TestCase": _Spec("test-case", "test", "testcase_default"),
    "GlossaryTerm": _Spec(
        "glossary",
        "glossary",
        "glossary_term_default",
        trigger="definition",
        required={"term": "Term {n}"},
    ),
    "Adr": _Spec(
        "adr", "adr", "adr_default", required={"description": "Why we chose it"}
    ),
    "Issue": _Spec("issue", "issue", "issue_default"),
    "Goal": _Spec("goal", "goal", "goal_default"),
    "MainGoal": _Spec("main-goal", "main_goal", "main_goal_default", trigger="content"),
    "ChangeRequest": _Spec("change-request", "change_request", "standard"),
    "Diagram": _Spec(
        "diagram",
        "diagram",
        "diagram_default",
        trigger="payload",
        required={
            "name": "Picture",
            "diagram_type": "flow",
            "payload_format": "mermaid",
        },
        before=_MERMAID,
        after=_MERMAID + "\n  B --> C",
    ),
    "Icd": _Spec("icd", "icd", "icd_default", trigger="semantic_description"),
    "Document": _Spec("document", "document", "document_default"),
    "WorkItem": _Spec("work-item", "work_item", "work_item_standard"),
    "TestPlan": _Spec("test-plan", "test_plan", "test_plan_default"),
}


@dataclass
class ContractEnv:
    """A workspace with an admin who writes over REST, MCP and the services."""

    workspace: Workspace
    ctx: AuthContext
    client: APIClient
    api_key: str
    monkeypatch: pytest.MonkeyPatch
    _counter: Any = field(default_factory=lambda: itertools.count(1))
    _root: Any = None

    def service(self, item_type: str) -> Any:
        return _SERVICES[item_type]()

    def required(self, item_type: str) -> dict[str, Any]:
        """The values a create of *item_type* needs besides its trigger field."""
        n = next(self._counter)
        values = {
            name: value.format(n=n) if isinstance(value, str) else value
            for name, value in SPECS[item_type].required.items()
        }
        if item_type == "ArchitectureElement":
            values["parent_id"] = str(self.root().id)
        if item_type == "Document":
            values["kind"] = Document.Kind.values[0]
        if item_type == "WorkItem":
            values["kind"] = WorkItem.Kind.values[0]
            values["document_id"] = str(self.item("Document").id)
        if item_type == "Icd":
            values["name"] = f"Interface {n}"
            values["source_element_id"] = str(self.element().id)
            values["target_element_id"] = str(self.element().id)
        return values

    def define_extended(self, item_type: str, name: str, **attribute: Any) -> None:
        """Add a workspace-only extended attribute, so a rule may name it."""
        from application.attribute_definition_service import AttributeDefinitionService

        self.arm()
        AttributeDefinitionService().create_workspace(
            self.ctx,
            item_type,
            self.workspace.id,
            {"name": name, "kind": "extended", "type": "text", **attribute},
        )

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

    def transition_rule(
        self,
        item_type: str,
        actions: list[dict],
        *,
        to: str,
        source: str | None = None,
    ) -> ReactionRule:
        """A ``transition``-trigger rule for one target (and optional source) state."""
        self.arm()
        trigger: dict[str, Any] = {"kind": "transition", "to": [to]}
        if source:
            trigger["from"] = [source]
        return ReactionRule.objects.create(
            tenant_id=self.ctx.tenant_id,
            workspace=self.workspace,
            key=f"t{ReactionRule.objects.count()}",
            name=RULE_NAME,
            item_type=item_type,
            trigger=trigger,
            actions=actions,
        )

    def item(self, item_type: str, **values: Any) -> Any:
        """An item written through its service; its trigger field is "before"."""
        self.arm()
        spec = SPECS[item_type]
        values = {**self.required(item_type), spec.trigger: spec.before, **values}
        return _create(self, item_type, values)

    def element(self) -> Any:
        self.arm()
        return self._element(self.root().id)

    def root(self) -> Any:
        """A tree has one root; every other element hangs below it."""
        if self._root is None:
            self._root = self._element(None)
        return self._root

    def _element(self, parent_id: UUID | None) -> Any:
        return ArchitectureService().create_architecture_element(
            workspace_id=self.workspace.id,
            title="Part",
            ctx=self.ctx,
            parent_id=parent_id,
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
        models = [model_for(item_type) for item_type in SPECS]
        for model in (Artifact, *models, ArtifactVersion, TraceLink):
            rows += model.objects.order_by("pk").values()
        return [*rows, Comment.objects.count()]


@pytest.fixture
def contract_env(authed_client, tenant, workspace, monkeypatch) -> ContractEnv:
    call_command("bootstrap_attribute_definitions", tenant=str(tenant.id))
    TenantContext.set_tenant(tenant.id)
    workspace.preset = {"name": "standard"}  # writes need no change_reason
    workspace.goals_enabled = True
    workspace.save(update_fields=["preset", "goals_enabled"])
    for item_type, spec in SPECS.items():
        create_default_workflow(
            workspace_id=workspace.id,
            preset=spec.preset,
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
# Services
# ---------------------------------------------------------------------------

_SERVICES: dict[str, type] = {
    "Requirement": RequirementService,
    "Risk": RiskService,
    "StakeholderNeed": StakeholderNeedService,
    "ArchitectureElement": ArchitectureService,
    "TestCase": TestService,
    "GlossaryTerm": GlossaryService,
    "Adr": AdrService,
    "Issue": IssueService,
    "Goal": GoalService,
    "MainGoal": MainGoalService,
    "ChangeRequest": ChangeRequestService,
    "Document": DocumentService,
    "WorkItem": WorkItemService,
    "TestPlan": TestPlanService,
}


def _create(env: ContractEnv, item_type: str, values: dict[str, Any]) -> Any:
    ctx, workspace_id = env.ctx, env.workspace.id
    if item_type == "Icd":
        payload = IcdCreateDTO(
            ctx=ctx, tenant_id=ctx.tenant_id, workspace_id=workspace_id, **values
        )
        item = create_icd(payload).icd
    elif item_type == "Diagram":
        values["content"] = values.pop("payload")
        item = create_diagram(
            tenant=env.workspace.tenant, workspace_id=workspace_id, ctx=ctx, **values
        )
    elif item_type in ("StakeholderNeed", "GlossaryTerm"):
        item = env.service(item_type).create(
            ctx=ctx, workspace_id=workspace_id, **values
        )
    elif item_type == "Goal":
        answer = env.service(item_type).create_version(
            ctx=ctx, workspace_id=workspace_id, **values
        )
        item = model_for(item_type).objects.get(id=answer["id"])
    elif item_type == "MainGoal":
        answer = env.service(item_type).create_manual(
            ctx=ctx, workspace_id=workspace_id, **values
        )
        item = model_for(item_type).objects.get(id=answer["id"])
    elif item_type == "WorkItem":
        document_id = values.pop("document_id")
        item = env.service(item_type).create_work_item(
            workspace_id, document_id, ctx, **values
        )
    else:
        noun = {
            "ArchitectureElement": "architecture_element",
            "TestCase": "test_case",
            "ChangeRequest": "change_request",
            "TestPlan": "test_plan",
        }.get(item_type, item_type.lower())
        item = getattr(env.service(item_type), f"create_{noun}")(
            workspace_id=workspace_id, ctx=ctx, **values
        )
    env.arm()
    return item


# ---------------------------------------------------------------------------
# Cells
# ---------------------------------------------------------------------------


def _call(env: ContractEnv, cell: Cell, item: Any, values: dict[str, Any]) -> tuple[bool, Any]:
    """Perform the cell's write; return (succeeded, error code)."""
    item_type, adapter, operation = cell
    spec = SPECS[item_type]
    if item_type == "Diagram" and operation in ("create", "update"):
        values["content"] = values.pop("payload")
        if operation == "update":
            values["payload_format"] = "mermaid"
    if adapter == "mcp":
        verb = "outdate" if operation == "delete" else operation
        if (item_type, operation) == ("MainGoal", "create"):
            verb = "create_manual"
        target = {} if item is None else {"id": str(item.id)}
        if item_type == "Goal" and item is not None:
            target = {"goal_id": str(item.id)}
        if operation == "update" and item_type in ("ArchitectureElement", "TestCase"):
            values = {"data": values}
        result = env.mcp(f"{spec.tool}.{verb}", **target, **values)
        return result.success, (result.error_code, result.details)
    method = {
        "create": "post",
        "update": "patch",
        "delete": "delete",
        "reactivate": "post",
        "transition": "post",
    }[operation]
    suffix = {
        "create": "",
        "update": f"{item.id if item is not None else ''}/",
        "delete": f"{item.id if item is not None else ''}/",
        "reactivate": f"{item.id if item is not None else ''}/reactivate/",
        "transition": f"{item.id if item is not None else ''}/transitions/",
    }[operation]
    path = rest_collection(spec.basename) + "/" + suffix
    response = env.rest(method, path, values)
    if response.status_code < 300:
        return True, None
    assert response.status_code == 400, response.content
    error = response.json()["error"]
    return False, (error["code"], error["details"])


def _goal_update(env: ContractEnv) -> None:
    """Over REST a Goal changes by a new version; PATCH is refused."""
    item = env.item("Goal")
    env.block("Goal", "title")
    refused = env.rest("patch", f"goals/{item.id}/", {"title": "After"})
    assert refused.status_code >= 400, refused.content
    before = env.stored()
    response = env.rest(
        "post",
        "goals/",
        {
            "workspace_id": str(env.workspace.id),
            "lineage_id": str(item.lineage_id),
            "title": "After",
        },
    )
    assert response.status_code == 400, response.content
    assert response.json()["error"]["details"] == {"rule_name": RULE_NAME}
    assert env.stored() == before


def _blocks(cell: Cell) -> Callable[[ContractEnv], None]:
    def probe(env: ContractEnv) -> None:
        item_type, _, operation = cell
        spec = SPECS[item_type]
        item = None if operation == "create" else env.item(item_type)
        # The same values both times; prerequisites exist before the rule does.
        values: dict[str, Any] = {}
        if operation == "create":
            values = {
                "workspace_id": str(env.workspace.id),
                **env.required(item_type),
            }
        values[spec.trigger] = spec.after
        rule = env.block(item_type, spec.trigger)
        before = env.stored()
        succeeded, error = _call(env, cell, item, dict(values))
        assert not succeeded
        assert error == ("RULE_BLOCKED", {"rule_name": RULE_NAME}), error
        assert env.stored() == before, "written despite the block"
        rule.delete()  # it was the rule, not the call, that failed
        succeeded, error = _call(env, cell, item, dict(values))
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


def _goal_delete(env: ContractEnv) -> None:
    """A Goal has no delete: DELETE is refused, archiving is its soft delete."""
    item = env.item("Goal")
    seen = watch_deletes(env, item)
    assert env.rest("delete", f"goals/{item.id}/").status_code == 405
    assert seen == []
    response = env.rest("post", f"goals/{item.id}/outdate/", {"change_reason": "old"})
    assert response.status_code == 200, response.content
    assert [entry[:2] for entry in seen] == [(item.artifact_id, 1)]


def _transition_call(
    env: ContractEnv,
    item_type: str,
    adapter: str,
    item: Any,
    target_state: str,
) -> tuple[bool, Any]:
    """Perform one transition through the cell's transport."""
    change = {"target_state": target_state, "change_reason": "probe"}
    if adapter == "rest":
        response = env.rest(
            "post",
            f"{rest_collection(SPECS[item_type].basename)}/{item.id}/transitions/",
            change,
        )
        if response.status_code < 300:
            return True, None
        assert response.status_code == 400, response.content
        error = response.json()["error"]
        return False, (error["code"], error["details"])
    # The generic artifact.transition tool is the MCP twin of the transition
    # route for every artifact type.
    result = env.mcp(
        "artifact.transition",
        artifact_id=str(item.artifact_id),
        item_type=item_type,
        **change,
    )
    return result.success, (result.error_code, result.details)


def _transition_probe(
    item_type: str, adapter: str
) -> Callable[[ContractEnv], None]:
    def probe(env: ContractEnv) -> None:
        item = env.item(item_type)
        env.arm()
        available = get_available_transitions(
            item.id, item_type, env.workspace.id
        )
        # Avoid the approval/verification/freeze gates: the probe tests the
        # reaction rule, not the workspace's mandatory-field policy.
        gated = {"approved", "verified", "freigegeben", "blocked"}
        targets = [
            t
            for t in available.transitions
            if not t.signature_gate and t.to_state.casefold() not in gated
        ]
        assert targets, f"{item_type}: no transition to probe"
        target = targets[0].to_state
        rule = env.transition_rule(
            item_type,
            [{"type": "block", "text": "Not like this"}],
            to=target,
            source=available.current_state,
        )
        before = env.stored()
        succeeded, error = _transition_call(
            env, item_type, adapter, item, target
        )
        assert not succeeded
        assert error == ("RULE_BLOCKED", {"rule_name": RULE_NAME}), error
        assert env.stored() == before, "transition wrote despite the block"
        assert state_reader.current_state(item_type, item.id) == available.current_state
        rule.delete()
        succeeded, error = _transition_call(
            env, item_type, adapter, item, target
        )
        assert succeeded, error
        assert state_reader.current_state(item_type, item.id) == target

    return probe


def _reactivate_probe(
    item_type: str, adapter: str
) -> Callable[[ContractEnv], None]:
    def probe(env: ContractEnv) -> None:
        item = env.item(item_type)
        env.arm()
        restored_state = state_reader.current_state(item_type, item.id)
        if not restored_state:
            # Some creators do not initialise WorkflowItemState; outdate() /
            # reactivate() lazily seed it at the definition's initial state.
            restored_state = initial_state_for(env.ctx, item_type, env.workspace.id)
        if item_type == "Goal":
            # Goal has no soft-delete flag: archiving is a workflow transition.
            env.service("Goal").archive(item.id, env.ctx, change_reason="old")
            env.arm()
            source_state = state_reader.current_state(item_type, item.id)
        else:
            outdate(
                item.id,
                item_type,
                env.workspace.id,
                env.ctx,
                reason="old",
            )
            env.arm()
            source_state = "outdated"
        rule = env.transition_rule(
            item_type,
            [{"type": "block", "text": "Not like this"}],
            to=restored_state,
            source=source_state,
        )
        before = env.stored()
        succeeded, error = _call(env, (item_type, adapter, "reactivate"), item, {})
        assert not succeeded
        assert error == ("RULE_BLOCKED", {"rule_name": RULE_NAME}), error
        assert env.stored() == before, "reactivation wrote despite the block"
        assert state_reader.current_state(item_type, item.id) == source_state
        rule.delete()
        succeeded, error = _call(env, (item_type, adapter, "reactivate"), item, {})
        assert succeeded, error
        if item_type == "Goal":
            assert state_reader.current_state(item_type, item.id) == restored_state
        else:
            assert (
                Artifact.objects.get(id=item.artifact_id).lifecycle_status
                == "active"
            )

    return probe


def _restore_work_item_probe(env: ContractEnv) -> None:
    """``WorkItemService.restore_work_item`` runs the transition hook."""
    item = env.item("WorkItem")
    env.arm()
    restored_state = state_reader.current_state("WorkItem", item.id)
    outdate(item.id, "WorkItem", env.workspace.id, env.ctx, reason="old")
    env.arm()
    rule = env.transition_rule(
        "WorkItem",
        [{"type": "block", "text": "Not like this"}],
        to=restored_state,
        source="outdated",
    )
    before = env.stored()
    with pytest.raises(RuleBlocked, match=RULE_NAME):
        env.service("WorkItem").restore_work_item(item.id, env.ctx)
    env.arm()
    assert env.stored() == before
    rule.delete()
    env.service("WorkItem").restore_work_item(item.id, env.ctx)
    env.arm()
    assert Artifact.objects.get(id=item.artifact_id).lifecycle_status == "active"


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
    for item_type in SPECS
    for adapter in ("rest", "mcp")
    for operation in ("create", "update", "delete")
}
for _item_type in SPECS:
    for _adapter in ("rest", "mcp"):
        CELL_PROBES[(_item_type, _adapter, "transition")] = _transition_probe(
            _item_type, _adapter
        )
        CELL_PROBES[(_item_type, _adapter, "reactivate")] = _reactivate_probe(
            _item_type, _adapter
        )
CELL_PROBES[("Goal", "rest", "delete")] = _goal_delete
CELL_PROBES[("Goal", "rest", "update")] = _goal_update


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
    # A re-parent is a hierarchy move; ``parent`` is structural, not an
    # attribute, so the rule names ``level`` -- the defined attribute the move
    # re-derives on the moved node.
    _refused("Requirement", "level", move)(env)


def _update_test_status(env: ContractEnv) -> None:
    # ``execution_status`` is stored in ``Artifact.custom_fields``; a workspace
    # must declare it as an attribute before a rule can name it.
    env.define_extended("TestCase", EXECUTION_STATUS_FIELD)
    _refused(
        "TestCase",
        EXECUTION_STATUS_FIELD,
        lambda env, item: env.service("TestCase").update_test_status(
            item.id, "Passed", env.ctx
        ),
    )(env)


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
        "Requirement", "sprint", lambda env, item: _new_artifact(env, {"sprint": "S1"})
    ),
    "application/artifact_service.py::ArtifactService.update_artifact": _refused(
        "Requirement",
        "sprint",
        lambda env, item: ArtifactService().update_artifact(
            item.artifact_id, env.ctx, custom_fields={"sprint": "S1"}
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
        "sprint",
        _requirement("update_requirement", custom_fields={"sprint": "S1"}),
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


def _creates(item_type: str) -> Callable[[ContractEnv], None]:
    spec = SPECS[item_type]

    def probe(env: ContractEnv) -> None:
        env.arm()
        values = {**env.required(item_type), spec.trigger: spec.after}
        env.block(item_type, spec.trigger)
        before = env.stored()
        with pytest.raises(RuleBlocked, match=RULE_NAME):
            _create(env, item_type, values)
        env.arm()
        assert env.stored() == before

    return probe


def _updates(
    item_type: str, method: str, trigger: str | None = None, **changes: Any
) -> Callable[[ContractEnv], None]:
    """``service.method(item.id, ctx, ...)``; by default the rule's field changes."""
    spec = SPECS[item_type]
    changes = changes or {spec.trigger: spec.after}
    return _refused(
        item_type,
        trigger or spec.trigger,
        lambda env, item: getattr(env.service(item_type), method)(
            # These two services take the context first.
            *(
                (env.ctx, item.id)
                if item_type in ("GlossaryTerm", "StakeholderNeed")
                else (item.id, env.ctx)
            ),
            **changes,
        ),
    )


def _update_diagram(env: ContractEnv, item: Any) -> None:
    update_diagram(
        diagram_id=item.id,
        payload_format="mermaid",
        content=SPECS["Diagram"].after,
        ctx=env.ctx,
    )


def _update_icd(**changes: Any) -> Callable[[ContractEnv, Any], None]:
    def call(env: ContractEnv, item: Any) -> None:
        update_icd(item.id, IcdUpdateDTO(ctx=env.ctx, **changes), env.ctx.tenant_id)

    return call


def _adapter_need(env: ContractEnv, item: Any) -> None:
    _stakeholder_need(
        {"title": "Asked for", "stakeholder": ["customer"]}, env.ctx, env.workspace.id
    )


def _service_writers(
    module: str, cls: str, probes: dict[str, Callable[[ContractEnv], None]]
) -> dict[str, Callable[[ContractEnv], None]]:
    return {f"{module}.py::{cls}.{name}": probe for name, probe in probes.items()}


for _module, _cls, _item_type, _create_name, _update_name in (
    ("adr_service", "AdrService", "Adr", "create_adr", "update_adr"),
    (
        "architecture_service",
        "ArchitectureService",
        "ArchitectureElement",
        "create_architecture_element",
        "update_architecture_element",
    ),
    (
        "change_request_service",
        "ChangeRequestService",
        "ChangeRequest",
        "create_change_request",
        "update_change_request",
    ),
    (
        "document_service",
        "DocumentService",
        "Document",
        "create_document",
        "update_document",
    ),
    ("glossary_service", "GlossaryService", "GlossaryTerm", "create", "update"),
    ("issue_service", "IssueService", "Issue", "create_issue", "update_issue"),
    (
        "stakeholder_need_service",
        "StakeholderNeedService",
        "StakeholderNeed",
        "create",
        "update",
    ),
    (
        "test_plan_service",
        "TestPlanService",
        "TestPlan",
        "create_test_plan",
        "update_test_plan",
    ),
    ("test_service", "TestService", "TestCase", "create_test_case", "update_test_case"),
    (
        "work_item_service",
        "WorkItemService",
        "WorkItem",
        "create_work_item",
        "update_work_item",
    ),
):
    WRITER_PROBES |= _service_writers(
        f"application/{_module}",
        _cls,
        {
            _create_name: _creates(_item_type),
            _update_name: _updates(_item_type, _update_name),
        },
    )

WRITER_PROBES |= {
    "application/issue_service.py::IssueService.assign_issue": _refused(
        "Issue",
        "assignee_id",
        lambda env, item: env.service("Issue").assign_issue(
            item.id, env.ctx.user_id, env.ctx
        ),
    ),
    "application/test_service.py::TestService.update_test_status": _update_test_status,
    "application/test_service.py::TestService.mark_reviewed": _updates(
        "TestCase", "mark_reviewed", "reviewed", reviewed=False
    ),
    "application/work_item_service.py::WorkItemService.set_progress": _refused(
        "WorkItem",
        "progress",
        lambda env, item: env.service("WorkItem").set_progress(item.id, 50, env.ctx),
    ),
    "application/work_item_service.py::WorkItemService.restore_work_item": _restore_work_item_probe,
    "application/goal_service.py::GoalService.create_version": _updates("Goal", "update"),
    "application/main_goal_service.py::MainGoalService._insert_with_next_sequence": (
        _creates("MainGoal")
    ),
    "application/interview_artifact_adapters.py::_stakeholder_need": _refused(
        "StakeholderNeed", "stakeholder", _adapter_need
    ),
    "diagram/manager.py::DiagramManager.create_diagram": _creates("Diagram"),
    "diagram/manager.py::DiagramManager.update_diagram": _refused(
        "Diagram", "payload", _update_diagram
    ),
    "icd/icd_manager.py::IcdManager.create_icd": _creates("Icd"),
    "icd/icd_manager.py::IcdManager.update_icd": _refused(
        "Icd", "semantic_description", _update_icd(semantic_description="After")
    ),
    "icd/icd_manager.py::_apply_custom_fields": _refused(
        "Icd", "protocol", _update_icd(custom_fields={"protocol": "REST"})
    ),
}
