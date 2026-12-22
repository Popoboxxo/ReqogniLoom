"""A-01 — every revision payload carries the Artifact envelope and core fields.

One case per type in ``artifact_diff_service._ENTITY_FIELDS``: create through
the type's own write path, set the Artifact-level fields, update through the
write path again and read the newest revision back.
"""
from __future__ import annotations

import json
import uuid

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from application.artifact_diff_service import _ENTITY_FIELDS, ArtifactDiffService
from application.artifact_version_service import (
    ArtifactVersionService,
    lineage_anchor_artifact_id,
    snapshot_fields,
)

ENVELOPE_KEYS = ("custom_fields", "owner", "reporter", "priority", "stakeholder")
BOOKKEEPING_KEYS = ("sort_key", "lifecycle_status", "artifact_parent_id")
XV = {"x": "1"}


@pytest.fixture
def env(db):
    from auth_tenancy.context import AuthContext, AuthMethod
    from persistence.models import Actor, Tenant, User, Workspace
    from persistence.tenancy import TenantContext
    from workflow.item_types import work_item_preset_key
    from workflow.services import create_default_workflow

    tenant = Tenant.objects.create(name="t-payload")
    TenantContext.set_tenant(tenant.id)
    workspace = Workspace.objects.create(
        tenant=tenant, name="ws-payload", goals_enabled=True
    )
    user = User.objects.create(
        username="payload", email="payload@example.com", tenant=tenant
    )
    create_default_workflow(
        workspace_id=workspace.id,
        preset="document_default",
        item_type="Document",
        tenant_id=tenant.id,
    )
    create_default_workflow(
        workspace_id=workspace.id,
        preset=work_item_preset_key("standard"),
        item_type="WorkItem",
        tenant_id=tenant.id,
    )
    owner = Actor.objects.create(
        tenant=tenant, kind="external", display_name="Owner"
    )
    ctx = AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=("admin",),
        auth_method=AuthMethod.BEARER_TOKEN,
        workspace_id=workspace.id,
    )
    return ctx, workspace, tenant, owner


def _set_envelope(artifact_id, owner, custom_fields=None):
    from persistence.models import Artifact

    values = {"owner": owner, "reporter": owner, "priority": "high"}
    if custom_fields is not None:
        values["custom_fields"] = custom_fields
    Artifact.objects.filter(pk=artifact_id).update(**values)


# Each builder returns (entity, update) — ``update()`` writes custom_fields x=2
# through the type's own write path and returns the fresh entity.


def _requirement(ctx, ws, tenant):
    from application.requirement_service import RequirementService

    svc = RequirementService()
    item = svc.create_requirement(ws.id, "Title one", ctx, custom_fields=XV)
    return item, lambda: svc.update_requirement(item.id, ctx, custom_fields={"x": "2"})


def _architecture(ctx, ws, tenant):
    from application.architecture_service import ArchitectureService

    svc = ArchitectureService()
    item = svc.create_architecture_element(ws.id, "Title one", ctx, custom_fields=XV)
    return item, lambda: svc.update_architecture_element(
        item.id, ctx, custom_fields={"x": "2"}
    )


def _test_case(ctx, ws, tenant):
    from application.test_service import TestService

    svc = TestService()
    item = svc.create_test_case(ws.id, "Title one", ctx, custom_fields=XV)
    return item, lambda: svc.update_test_case(item.id, ctx, custom_fields={"x": "2"})


def _need(ctx, ws, tenant):
    from application.stakeholder_need_service import StakeholderNeedService
    from persistence.models import StakeholderNeed

    svc = StakeholderNeedService()
    dto = svc.create(ctx, ws.id, "Title one", custom_fields=XV)

    def update():
        svc.update(ctx, dto.id, custom_fields={"x": "2"})
        return StakeholderNeed.objects.get(id=dto.id)

    return StakeholderNeed.objects.get(id=dto.id), update


def _adr(ctx, ws, tenant):
    from application.adr_service import AdrService

    svc = AdrService()
    item = svc.create_adr(ws.id, "Title one", "desc", ctx, custom_fields=XV)
    return item, lambda: svc.update_adr(item.id, ctx, custom_fields={"x": "2"})


def _risk(ctx, ws, tenant):
    from application.risk_service import RiskService

    svc = RiskService()
    item = svc.create_risk(ws.id, "Title one", "low", "low", ctx, custom_fields=XV)
    return item, lambda: svc.update_risk(item.id, ctx, custom_fields={"x": "2"})


def _issue(ctx, ws, tenant):
    from application.issue_service import IssueService

    svc = IssueService()
    item = svc.create_issue(ws.id, "Title one", ctx, custom_fields=XV)
    return item, lambda: svc.update_issue(item.id, ctx, custom_fields={"x": "2"})


def _glossary(ctx, ws, tenant):
    from application.glossary_service import GlossaryService
    from persistence.models import GlossaryTerm

    svc = GlossaryService()
    dto = svc.create(ctx, ws.id, "Term", "Definition", custom_fields=XV)

    def update():
        svc.update(ctx, dto.id, custom_fields={"x": "2"})
        return GlossaryTerm.objects.get(id=dto.id)

    return GlossaryTerm.objects.get(id=dto.id), update


def _diagram(ctx, ws, tenant):
    from diagram.manager import DiagramManager
    from persistence.models import Artifact

    manager = DiagramManager()
    item = manager.create_diagram(
        name="Diagram",
        diagram_type="mermaid",
        payload_format="mermaid",
        content="graph TD\n A-->B",
        tenant=tenant,
        workspace_id=ws.id,
    )

    def update():
        # DiagramManager takes no custom_fields: they are written on the Artifact.
        Artifact.objects.filter(pk=item.artifact_id).update(custom_fields={"x": "2"})
        manager.update_diagram(
            diagram_id=item.id,
            payload_format="mermaid",
            content="graph TD\n A-->C",
        )
        item.refresh_from_db()
        return item

    return item, update


def _goal(ctx, ws, tenant):
    from application.goal_service import GoalService
    from application.models import Goal

    svc = GoalService()
    first = svc.create_version(
        workspace_id=ws.id, title="Title one", ctx=ctx, custom_fields=XV
    )
    item = Goal.objects.get(id=first["id"])

    def update():
        new = svc.update(item.id, ctx=ctx, custom_fields={"x": "2"})
        return Goal.objects.get(id=new["id"])

    return item, update


def _main_goal(ctx, ws, tenant):
    from application.main_goal_service import MainGoalService
    from application.models import MainGoal

    svc = MainGoalService()
    first = svc.create_manual(workspace_id=ws.id, content="one", ctx=ctx)
    item = MainGoal.objects.get(id=first["id"])

    def update():
        new = svc.create_manual(workspace_id=ws.id, content="two", ctx=ctx)
        return MainGoal.objects.get(id=new["id"])

    return item, update


def _document(ctx, ws, tenant):
    from application.document_service import DocumentService

    svc = DocumentService()
    item = svc.create_document(
        ws.id, ctx, title="Title one", kind="Concept", custom_fields=XV
    )
    return item, lambda: svc.update_document(item.id, ctx, custom_fields={"x": "2"})


def _work_item(ctx, ws, tenant):
    from application.work_item_service import WorkItemService

    document, _ = _document(ctx, ws, tenant)
    svc = WorkItemService()
    item = svc.create_work_item(
        ws.id, document.id, ctx, kind="Step", title="Title one", custom_fields=XV
    )
    return item, lambda: svc.update_work_item(item.id, ctx, custom_fields={"x": "2"})


def _icd(ctx, ws, tenant):
    from application.architecture_service import ArchitectureService
    from icd.icd_manager import IcdCreateDTO, IcdManager, IcdUpdateDTO
    from icd.models import Icd

    arch = ArchitectureService()
    source = arch.create_architecture_element(ws.id, "Source", ctx)
    target = arch.create_architecture_element(
        ws.id, "Target", ctx, parent_id=source.id
    )
    manager = IcdManager()
    result = manager.create_icd(
        IcdCreateDTO(
            workspace_id=ws.id,
            tenant_id=tenant.id,
            name="Icd",
            source_element_id=source.id,
            target_element_id=target.id,
            custom_fields=XV,
        )
    )
    icd_id = result.icd.id

    def update():
        manager.update_icd(
            icd_id, IcdUpdateDTO(custom_fields={"x": "2"}), tenant_id=tenant.id
        )
        return Icd.objects.get(id=icd_id)

    return Icd.objects.get(id=icd_id), update


def _change_request(ctx, ws, tenant):
    from application.change_request_service import ChangeRequestService

    svc = ChangeRequestService()
    item = svc.create_change_request(ws.id, "Title one", ctx, custom_fields=XV)
    return item, lambda: svc.update_change_request(
        item.id, ctx=ctx, custom_fields={"x": "2"}
    )


def _test_plan(ctx, ws, tenant):
    from application.test_plan_service import TestPlanService

    svc = TestPlanService()
    item = svc.create_test_plan(ws.id, "Title one", ctx, custom_fields=XV)
    return item, lambda: svc.update_test_plan(item.id, ctx, custom_fields={"x": "2"})


BUILDERS = {
    "Requirement": _requirement,
    "ArchitectureElement": _architecture,
    "TestCase": _test_case,
    "StakeholderNeed": _need,
    "Adr": _adr,
    "Risk": _risk,
    "Issue": _issue,
    "GlossaryTerm": _glossary,
    "Diagram": _diagram,
    "Goal": _goal,
    "MainGoal": _main_goal,
    "Document": _document,
    "WorkItem": _work_item,
    "Icd": _icd,
    "ChangeRequest": _change_request,
    "TestPlan": _test_plan,
}


def test_every_versioned_type_is_covered():
    assert set(BUILDERS) == set(_ENTITY_FIELDS)


def _latest_payload(item_type, entity, ctx):
    anchor = entity.artifact_id
    if item_type == "Goal":
        from application.models import Goal

        anchor = lineage_anchor_artifact_id(Goal, entity.lineage_id)
    elif item_type == "MainGoal":
        from application.models import MainGoal

        anchor = lineage_anchor_artifact_id(MainGoal, workspace_id=entity.workspace_id)
    service = ArtifactVersionService()
    latest = service.list_revisions(anchor, ctx)[-1]
    return service.get_payload(anchor, latest["version"], ctx)


@pytest.mark.django_db
@pytest.mark.parametrize("item_type", sorted(BUILDERS))
def test_update_records_custom_fields_owner_priority(env, item_type):
    ctx, ws, tenant, owner = env
    entity, update = BUILDERS[item_type](ctx, ws, tenant)
    _set_envelope(entity.artifact_id, owner)

    updated = update()
    payload = _latest_payload(item_type, updated, ctx)

    json.dumps(payload)
    for key in ENVELOPE_KEYS:
        assert key in payload, key
    for key in BOOKKEEPING_KEYS:
        assert key not in payload, key
    for key in _ENTITY_FIELDS[item_type]:
        assert key in payload, key
    if item_type != "MainGoal":  # create_manual takes no custom_fields
        assert payload["custom_fields"]["x"] == "2"
    if item_type not in ("Goal", "MainGoal"):  # new row = new, ownerless Artifact
        assert payload["owner"] == str(owner.id)
        assert payload["reporter"] == str(owner.id)
        assert payload["priority"] == "high"


@pytest.mark.django_db
@pytest.mark.parametrize("item_type", sorted(BUILDERS))
def test_snapshot_costs_one_query_and_flattens_actors(env, item_type):
    ctx, ws, tenant, owner = env
    entity, _ = BUILDERS[item_type](ctx, ws, tenant)
    _set_envelope(entity.artifact_id, owner, custom_fields={"x": "1"})
    entity = type(entity).objects.get(pk=entity.pk)

    with CaptureQueriesContext(connection) as queries:
        payload = snapshot_fields(entity, item_type)

    # Icd.parameters_snapshot is its own (pre-existing) child-row query.
    assert len(queries) == (2 if item_type == "Icd" else 1)
    assert payload["owner"] == str(owner.id)
    assert payload["custom_fields"] == {"x": "1"}
    json.dumps(payload)


@pytest.mark.django_db
@pytest.mark.parametrize("item_type", sorted(BUILDERS))
def test_entity_diff_does_not_show_filled_custom_fields_as_empty(env, item_type):
    ctx, ws, tenant, owner = env
    entity, _ = BUILDERS[item_type](ctx, ws, tenant)
    _set_envelope(entity.artifact_id, owner, custom_fields={"x": "1"})
    entity = type(entity).objects.get(pk=entity.pk)

    snapshot = ArtifactDiffService._entity_to_snapshot(entity, item_type)

    assert snapshot["custom_fields"] == {"x": "1"}
    assert snapshot["owner"] == str(owner.id)
    assert snapshot["priority"] == "high"


@pytest.mark.django_db
def test_adr_decision_versioned(env):
    from application.adr_service import AdrService

    ctx, ws, tenant, _ = env
    svc = AdrService()
    adr = svc.create_adr(ws.id, "Title one", "desc", ctx, decision="old")
    svc.update_adr(adr.id, ctx, decision="new")

    assert _latest_payload("Adr", adr, ctx)["decision"] == "new"


@pytest.mark.django_db
def test_acceptance_criteria_and_level_writes_record_a_revision(env):
    from application.requirement_service import RequirementService

    ctx, ws, tenant, _ = env
    svc = RequirementService()
    item = svc.create_requirement(ws.id, "Title one", ctx)
    svc.set_acceptance_criteria(item.id, ctx, [{"text": "a", "fulfilled": False}])
    svc.update_acceptance_criterion(item.id, ctx, 0, fulfilled=True)

    payload = _latest_payload("Requirement", item, ctx)
    assert payload["acceptance_criteria_items"][0]["fulfilled"] is True

    svc.set_manual_level(item.id, ctx, 3)
    assert _latest_payload("Requirement", item, ctx)["level"] == 3


@pytest.mark.django_db
def test_assign_issue_records_a_revision(env):
    from application.issue_service import IssueService

    ctx, ws, tenant, _ = env
    svc = IssueService()
    issue = svc.create_issue(ws.id, "Title one", ctx)
    assignee = uuid.uuid4()
    svc.assign_issue(issue.id, assignee, ctx)

    assert _latest_payload("Issue", issue, ctx)["assignee_id"] == str(assignee)


@pytest.mark.django_db
def test_diff_shows_new_fields_as_added_once(env):
    ctx, ws, tenant, _ = env
    entity, update = _requirement(ctx, ws, tenant)
    versions = ArtifactVersionService()
    old = versions.record(entity.artifact_id, {"title": "Title one"}, ctx)
    update()
    new = versions.list_revisions(entity.artifact_id, ctx)[-1]["version"]

    result = ArtifactDiffService().diff(entity.artifact_id, old, new, ctx)

    entries = [f for f in result["fields"] if f["name"] == "custom_fields"]
    assert [f["status"] for f in entries] == ["added"]


# ---------------------------------------------------------------------------
# Writers that run after (or beside) the type's own service
# ---------------------------------------------------------------------------


def _gateway_priority(ctx, item_type, entity):
    from application.artifact_attribute_gateway import (
        ArtifactAttributeGateway,
        AttributeValues,
    )
    from attribute_definitions.global_definition_store import (
        GlobalAttributeDefinitionStore,
    )

    priority = {
        "name": "priority",
        "kind": "core",
        "type": "text",
        "visible": True,
        "editable": True,
    }
    GlobalAttributeDefinitionStore().initialize(
        ctx.tenant_id, item_type, "minimal", [priority]
    )
    ArtifactAttributeGateway().write(
        ctx, item_type, entity, AttributeValues(core={"priority": "low"})
    )


def _update_artifact(ctx, item_type, entity):
    """Diagram/MainGoal have no attribute definition: the generic service path."""
    from application.artifact_service import ArtifactService

    ArtifactService().update_artifact(
        entity.artifact_id, ctx, custom_fields={"y": "low"}
    )
    if item_type == "Diagram":
        entity.refresh_from_db(fields=["current_revision"])


def _written(item_type, payload):
    if item_type in ("Diagram", "MainGoal"):
        return payload["custom_fields"].get("y")
    return payload["priority"]


def _revisions(artifact_id, ctx):
    return [
        r["version"]
        for r in ArtifactVersionService().list_revisions(artifact_id, ctx)
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "item_type,write", [("Icd", _gateway_priority), ("Diagram", _update_artifact)]
)
def test_late_write_advances_the_own_revision_counter(env, item_type, write):
    ctx, ws, tenant, _ = env
    entity, update = BUILDERS[item_type](ctx, ws, tenant)

    write(ctx, item_type, entity)

    assert entity.current_revision == 2
    assert _written(item_type, _latest_payload(item_type, entity, ctx)) == "low"
    updated = update()  # must not collide on uq_artifact_version_revision
    assert updated.current_revision == 3
    assert _revisions(entity.artifact_id, ctx) == [1, 2, 3]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "item_type,write", [("Goal", _gateway_priority), ("MainGoal", _update_artifact)]
)
def test_late_write_amends_the_lineage_revision(env, item_type, write):
    ctx, ws, tenant, _ = env
    first, update = BUILDERS[item_type](ctx, ws, tenant)
    second = update()

    write(ctx, item_type, second)

    assert _revisions(first.artifact_id, ctx) == [1, 2]
    assert _written(item_type, _latest_payload(item_type, second, ctx)) == "low"
    update()  # lineage numbering stays free
    assert _revisions(first.artifact_id, ctx) == [1, 2, 3]


@pytest.mark.django_db
def test_update_artifact_records_custom_fields(env):
    from application.artifact_service import ArtifactService

    ctx, ws, tenant, _ = env
    entity, _update = _requirement(ctx, ws, tenant)

    ArtifactService().update_artifact(
        entity.artifact_id, ctx, custom_fields={"x": "9"}
    )

    assert _latest_payload("Requirement", entity, ctx)["custom_fields"] == {"x": "9"}
