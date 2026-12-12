"""Query-shape regression for the ``?status=`` list filters (BE-11).

``RequirementService.list_requirements`` and ``TestService.list_test_cases``
resolved a status filter by materialising every matching entity id and then
building an ``IN (...)`` list in Python. That made the query (and its parameter
list) grow with the workspace even though the caller only renders one page.

This module pins the replacement — ``workflow.state_reader.projected_state_q``,
a SQL subquery on ``WorkflowItemState`` plus the ``Artifact.lifecycle_status``
exclusion — and the behaviour it has to keep:

* an explicit status matches the stored workflow state;
* an item with **no** ``WorkflowItemState`` row falls back to the preset's
  initial state;
* a soft-deleted item projects ``"outdated"``, even though its workflow state
  is preserved (D-3);
* the compiled query's parameter count does not grow with the row count.

No DB is required to read this file; CI runs it against the test stack.
"""
from __future__ import annotations

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from application.architecture_service import ArchitectureService
from application.requirement_service import RequirementService
from application.test_service import TestService
from auth_tenancy.context import AuthContext
from persistence.models import Artifact, Requirement, Tenant, TestCase, User, Workspace
from persistence.tenancy import TenantContext
from workflow.models import WorkflowItemState
from workflow.services import create_default_workflow

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _env(slug: str, *, with_workflow: bool = False) -> dict:
    tenant = Tenant.objects.create(name=f"t-{slug}", slug=f"t-{slug}")
    user = User.objects.create(
        username=f"u-{slug}", email=f"{slug}@example.com", tenant=tenant
    )
    TenantContext.set_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(tenant=tenant, name=f"ws-{slug}")
        if with_workflow:
            create_default_workflow(
                workspace_id=workspace.id,
                preset="standard",
                item_type="Requirement",
                tenant_id=tenant.id,
            )
            create_default_workflow(
                workspace_id=workspace.id,
                preset="testcase_default",
                item_type="TestCase",
                tenant_id=tenant.id,
            )
    finally:
        TenantContext.clear_tenant()
    return {
        "tenant": tenant,
        "workspace": workspace,
        "ctx": AuthContext(
            user_id=user.id,
            tenant_id=tenant.id,
            active_roles=("editor",),
            auth_method="test",
        ),
    }


def _requirement(env, title: str) -> Requirement:
    return RequirementService().create_requirement(
        workspace_id=env["workspace"].id, title=title, ctx=env["ctx"]
    )


def _test_case(env, title: str) -> TestCase:
    return TestService().create_test_case(
        workspace_id=env["workspace"].id, title=title, ctx=env["ctx"]
    )


def _architecture(env, title: str):
    return ArchitectureService().create_architecture_element(
        workspace_id=env["workspace"].id, title=title, ctx=env["ctx"]
    )


def _create_architecture_workflow(env) -> None:
    """Provision the ArchitectureElement definition so state rows can move.

    ``create_architecture_element`` initialises workflow state best-effort and
    silently skips it when the workspace has no definition (see its
    ``initialize_workflow_states`` try/except), so a test that wants a real
    stored state must create the definition first.
    """
    TenantContext.set_tenant(env["tenant"].id)
    try:
        create_default_workflow(
            workspace_id=env["workspace"].id,
            preset="architecture_default",
            item_type="ArchitectureElement",
            tenant_id=env["tenant"].id,
        )
    finally:
        TenantContext.clear_tenant()


def _set_state(item_id, item_type: str, state: str) -> None:
    WorkflowItemState.unscoped.filter(item_id=item_id, item_type=item_type).update(
        current_state=state
    )


# ---------------------------------------------------------------------------
# Correctness
# ---------------------------------------------------------------------------


def test_requirement_status_matches_stored_state_and_initial_fallback():
    """No definition → no state row → the preset initial state falls back."""
    env = _env("be11-fallback")
    first = _requirement(env, "First")
    second = _requirement(env, "Second")

    ids = {
        row.id
        for row in RequirementService().list_requirements(
            env["workspace"].id, env["ctx"], status="draft"
        )
    }

    assert {first.id, second.id} <= ids
    assert not RequirementService().list_requirements(
        env["workspace"].id, env["ctx"], status="approved"
    )


def test_requirement_status_matches_workflow_state():
    env = _env("be11-state", with_workflow=True)
    draft = _requirement(env, "Still draft")
    approved = _requirement(env, "Approved")
    _set_state(approved.id, "Requirement", "approved")

    service = RequirementService()
    approved_ids = {
        row.id
        for row in service.list_requirements(
            env["workspace"].id, env["ctx"], status="approved"
        )
    }
    draft_ids = {
        row.id
        for row in service.list_requirements(
            env["workspace"].id, env["ctx"], status="draft"
        )
    }

    assert approved_ids == {approved.id}
    assert draft_ids == {draft.id}


def test_soft_deleted_requirement_projects_outdated():
    env = _env("be11-outdated", with_workflow=True)
    kept = _requirement(env, "Kept")
    deleted = _requirement(env, "Deleted")
    RequirementService().delete_requirement(deleted.id, env["ctx"])

    service = RequirementService()
    # #2223: "outdated" is the lifecycle axis, not a workflow state. The
    # projection below must still be exercised — the row is soft-deleted, so it
    # carries Artifact.lifecycle_status="outdated" (D-3).
    outdated_ids = {
        row.id
        for row in service.list_requirements(
            env["workspace"].id, env["ctx"], lifecycle_status="outdated"
        )
    }
    draft_ids = {
        row.id
        for row in service.list_requirements(
            env["workspace"].id, env["ctx"], status="draft"
        )
    }

    assert outdated_ids == {deleted.id}
    assert kept.id in draft_ids
    assert deleted.id not in draft_ids


def test_test_case_status_matches_workflow_state_and_initial_fallback():
    env = _env("be11-tc", with_workflow=True)
    draft = _test_case(env, "Still draft")
    approved = _test_case(env, "Approved")
    _set_state(approved.id, "TestCase", "approved")

    service = TestService()
    approved_ids = {
        row.id
        for row in service.list_test_cases(
            env["workspace"].id, env["ctx"], status="approved"
        )
    }
    draft_ids = {
        row.id
        for row in service.list_test_cases(
            env["workspace"].id, env["ctx"], status="draft"
        )
    }

    assert approved_ids == {approved.id}
    assert draft_ids == {draft.id}


def test_architecture_status_matches_workflow_state_and_initial_fallback():
    """AUD-003: the architecture list filters status in SQL, same projection."""
    env = _env("be11-arch", with_workflow=True)
    _create_architecture_workflow(env)
    draft = _architecture(env, "Still draft")
    # I5 invariant: only one root per workspace.
    approved = ArchitectureService().create_architecture_element(
        workspace_id=env["workspace"].id,
        title="Approved",
        ctx=env["ctx"],
        parent_id=draft.id,
    )
    _set_state(approved.id, "ArchitectureElement", "approved")

    service = ArchitectureService()
    approved_ids = {
        row.id
        for row in service.list_architecture_elements(
            env["workspace"].id, env["ctx"], status="approved"
        )
    }
    draft_ids = {
        row.id
        for row in service.list_architecture_elements(
            env["workspace"].id, env["ctx"], status="draft"
        )
    }

    assert approved_ids == {approved.id}
    assert draft_ids == {draft.id}


def test_architecture_search_is_pushed_into_the_queryset():
    """AUD-003: search filters title/description/uid exactly as before."""
    env = _env("be11-arch-search")
    matching = _architecture(env, "Payment Gateway Component")
    # I5 invariant: only one root per workspace.
    other = ArchitectureService().create_architecture_element(
        workspace_id=env["workspace"].id,
        title="Unrelated Component",
        ctx=env["ctx"],
        parent_id=matching.id,
    )

    ids = {
        row.id
        for row in ArchitectureService().list_architecture_elements(
            env["workspace"].id, env["ctx"], search="payment gateway"
        )
    }

    assert ids == {matching.id}
    assert other.id not in ids


def test_architecture_soft_deleted_projects_outdated():
    """AUD-003: status=outdated keeps its universal soft-delete meaning."""
    env = _env("be11-arch-outdated", with_workflow=True)
    _create_architecture_workflow(env)
    kept = _architecture(env, "Kept")
    # I5 invariant: only one root per workspace.
    deleted = ArchitectureService().create_architecture_element(
        workspace_id=env["workspace"].id,
        title="Deleted",
        ctx=env["ctx"],
        parent_id=kept.id,
    )
    ArchitectureService().delete_architecture_element(
        arch_el_id=deleted.id, ctx=env["ctx"]
    )

    service = ArchitectureService()
    outdated_ids = {
        row.id
        for row in service.list_architecture_elements(
            env["workspace"].id, env["ctx"], status="outdated"
        )
    }
    draft_ids = {
        row.id
        for row in service.list_architecture_elements(
            env["workspace"].id, env["ctx"], status="draft"
        )
    }

    assert outdated_ids == {deleted.id}
    assert kept.id in draft_ids
    assert deleted.id not in draft_ids


# ---------------------------------------------------------------------------
# Query shape: no per-row parameters
# ---------------------------------------------------------------------------


def _compiled_requirement_list_sql(env, status: str):
    queryset = RequirementService().list_requirements(
        env["workspace"].id, env["ctx"], status=status
    )
    sql, params = queryset.query.get_compiler(connection=connection).as_sql()
    return sql, params


def test_status_filter_is_a_subquery_with_a_constant_parameter_list():
    env = _env("be11-shape", with_workflow=True)
    for index in range(2):
        _requirement(env, f"Small {index}")
    small_sql, small_params = _compiled_requirement_list_sql(env, "draft")

    for index in range(6):
        _requirement(env, f"Large {index}")
    large_sql, large_params = _compiled_requirement_list_sql(env, "draft")

    # The filter runs inside SQL against we_item_state, not as a Python-built
    # ``IN`` list of entity ids.
    assert "we_item_state" in small_sql
    assert "we_item_state" in large_sql
    # Doubling/tripling the row count must not add a single bind parameter.
    assert len(large_params) == len(small_params)
    # A small constant number of binds (tenant/workspace/state + the
    # lifecycle/outdated guards), never one per row.
    assert len(small_params) <= 20


def test_status_filter_drops_the_outdated_rows_even_with_include_deleted():
    env = _env("be11-include", with_workflow=True)
    kept = _requirement(env, "Kept")
    deleted = _requirement(env, "Deleted")
    requirement = Requirement.unscoped.get(id=deleted.id)
    Artifact.unscoped.filter(id=requirement.artifact_id).update(
        lifecycle_status="outdated"
    )

    with CaptureQueriesContext(connection) as captured:
        rows = list(
            RequirementService().list_requirements(
                env["workspace"].id,
                env["ctx"],
                include_deleted=True,
                status="draft",
            )
        )

    ids = {row.id for row in rows}
    assert kept.id in ids
    assert deleted.id not in ids
    assert any("we_item_state" in query["sql"] for query in captured.captured_queries)
