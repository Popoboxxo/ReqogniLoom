"""SysEng 2.0 N5 (test.derive_from_requirement) — REST layer tests.

Covers the REST surface of the N5 Draft/Accept flow that sits on top of the
already-tested `AiDerivationService.derive_testcase_from_requirement()`
(application/tests/test_ai_derivation_service.py) and `TestToolGroup`
(mcp_server/tests/test_tool_groups.py):

- POST /api/v1/requirements/{pk}/derive-testcase/ returns a TestCase draft
  and 404s for an unknown requirement.
- TestCaseSerializer accepts the new `steps` and `linked_requirement_id`
  fields.
- POST /api/v1/testcases/ (TestCaseViewSet.create) forwards `steps` to
  TestService.create_test_case() and creates a 'verifies' TraceLink when
  `linked_requirement_id` is supplied.
"""
from __future__ import annotations

import uuid

import pytest
from rest_framework.test import APIRequestFactory

from application.requirement_service import RequirementService
from application.test_steps import normalize_steps
from auth_tenancy.context import AuthContext
from link_types.workspace_store import provision_workspace_link_types
from persistence.models import Tenant, TraceLink, User
from persistence.models import Workspace as PersistenceWorkspace
from persistence.tenancy import TenantContext
from rest_api.serializers import TestCaseSerializer
from rest_api.views import RequirementViewSet, TestCaseViewSet

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def tenant():
    return Tenant.objects.create(name="n5-rest-tenant", slug="n5-rest-tenant")


@pytest.fixture
def user(tenant):
    return User.objects.create(username="n5resttuser", email="n5rest@example.com", tenant=tenant)


@pytest.fixture
def auth_context(user):
    return AuthContext(
        user_id=user.id,
        tenant_id=user.tenant.id,
        active_roles=("editor",),
        auth_method="test",
        api_key_id=None,
        tenant_name="n5-rest-tenant",
    )


@pytest.fixture
def workspace(tenant):
    TenantContext.set_tenant(tenant.id)
    try:
        ws = PersistenceWorkspace.objects.create(tenant=tenant, name="n5-rest-ws")
        # Link validation is always-on: an unprovisioned workspace has an
        # empty link-type catalog and rejects every trace link, including the
        # `verifies` link TestCaseViewSet writes for linked_requirement_id.
        provision_workspace_link_types(workspace_id=ws.id, tenant_id=tenant.id)
        return ws
    finally:
        TenantContext.clear_tenant()


def _request(method: str, path: str, auth_context: AuthContext, data: dict | None = None):
    factory = APIRequestFactory()
    req_fn = getattr(factory, method)
    req = req_fn(path, data, format="json") if data is not None else req_fn(path)
    req.auth_context = auth_context
    return req


# ---------------------------------------------------------------------------
# RequirementViewSet.derive_testcase
# ---------------------------------------------------------------------------


def test_derive_testcase_action_returns_draft(auth_context, workspace):
    req = RequirementService().create_requirement(
        workspace_id=workspace.id, title="The system shall log in users", ctx=auth_context
    )

    http_req = _request("post", f"/api/v1/requirements/{req.id}/derive-testcase/", auth_context)
    view = RequirementViewSet.as_view({"post": "derive_testcase"})
    response = view(http_req, pk=str(req.id))

    assert response.status_code == 200
    assert response.data["requirement_id"] == str(req.id)
    draft = response.data["draft"]
    assert set(draft.keys()) == {"title", "description", "steps"}
    assert draft["title"]
    assert len(draft["steps"]) >= 1


def test_derive_testcase_action_missing_requirement_returns_404(auth_context, workspace):
    missing_id = uuid.uuid4()
    http_req = _request("post", f"/api/v1/requirements/{missing_id}/derive-testcase/", auth_context)
    view = RequirementViewSet.as_view({"post": "derive_testcase"})
    response = view(http_req, pk=str(missing_id))

    assert response.status_code == 404


# ---------------------------------------------------------------------------
# TestCaseSerializer — steps / linked_requirement_id
# ---------------------------------------------------------------------------


def test_testcase_serializer_accepts_steps_and_linked_requirement_id(workspace):
    linked_id = uuid.uuid4()
    ser = TestCaseSerializer(
        data={
            "workspace_id": str(workspace.id),
            "title": "Login test",
            "description": "Verifies login",
            "steps": [{"step": "Open login page", "expected_result": "Page loads"}],
            "linked_requirement_id": str(linked_id),
        }
    )
    assert ser.is_valid(), ser.errors
    # Issue #1564: the legacy pair is accepted on write and normalised.
    assert [step["step_type"] for step in ser.validated_data["steps"]] == [
        "when",
        "then",
    ]
    assert ser.validated_data["steps"][0]["text"] == "Open login page"
    assert ser.validated_data["linked_requirement_id"] == linked_id


def test_testcase_serializer_steps_and_linked_requirement_id_are_optional(workspace):
    ser = TestCaseSerializer(
        data={"workspace_id": str(workspace.id), "title": "Login test"}
    )
    assert ser.is_valid(), ser.errors
    assert ser.validated_data.get("steps") == []
    assert "linked_requirement_id" not in ser.validated_data or (
        ser.validated_data.get("linked_requirement_id") is None
    )


def test_testcase_serializer_invalid_steps_is_a_field_error(workspace):
    """H-223: a domain ValidationError must surface as a 400, never as a 500."""
    ser = TestCaseSerializer(
        data={
            "workspace_id": str(workspace.id),
            "title": "Login test",
            "steps": [{"step_type": "bogus", "text": "does not matter"}],
        }
    )

    assert ser.is_valid() is False
    assert "steps" in ser.errors


# ---------------------------------------------------------------------------
# TestCaseViewSet.create — steps forwarding + verifies TraceLink
# ---------------------------------------------------------------------------


def test_testcase_create_forwards_steps(auth_context, workspace):
    steps = [
        {"step": "Open login page", "expected_result": "Page loads"},
        {"step": "Submit valid credentials", "expected_result": "User is logged in"},
    ]
    http_req = _request(
        "post",
        "/api/v1/testcases/",
        auth_context,
        data={
            "workspace_id": str(workspace.id),
            "title": "Login test",
            "description": "Verifies login",
            "steps": steps,
        },
    )
    view = TestCaseViewSet.as_view({"post": "create"})
    response = view(http_req)

    assert response.status_code == 201
    normalized = normalize_steps(steps)
    assert response.data["steps"] == normalized
    # The row was written in the typed shape, so nothing was "normalised on
    # read"; the flag only fires for a stored legacy row.
    assert response.data["steps_legacy_normalized"] is False


# ---------------------------------------------------------------------------
# TestCaseViewSet.partial_update — steps forwarding (Task 22)
# ---------------------------------------------------------------------------


def test_testcase_partial_update_forwards_steps(auth_context, workspace):
    """Task 22: `partial_update` validated `steps` via `TestCaseSerializer`
    but never forwarded it to `update_test_case()` — every PATCH from the new
    `steps_editor` widget (TestCaseArtifactForm.tsx) silently no-op'd (200 OK,
    unchanged `steps` on the very next GET). Proven live against a real dev
    workspace before this fix; this is the regression test for that fix.
    """
    create_req = _request(
        "post",
        "/api/v1/testcases/",
        auth_context,
        data={"workspace_id": str(workspace.id), "title": "Login test"},
    )
    create_view = TestCaseViewSet.as_view({"post": "create"})
    created = create_view(create_req)
    assert created.status_code == 201
    assert created.data["steps"] == []

    steps = [{"step": "Open login page", "expected_result": "Page loads"}]
    patch_req = _request(
        "patch",
        f"/api/v1/testcases/{created.data['id']}/",
        auth_context,
        data={"steps": steps},
    )
    patch_view = TestCaseViewSet.as_view({"patch": "partial_update"})
    patched = patch_view(patch_req, pk=created.data["id"])

    assert patched.status_code == 200
    assert patched.data["steps"] == normalize_steps(steps)

    get_req = _request("get", f"/api/v1/testcases/{created.data['id']}/", auth_context)
    get_view = TestCaseViewSet.as_view({"get": "retrieve"})
    refetched = get_view(get_req, pk=created.data["id"])
    assert refetched.data["steps"] == normalize_steps(steps)


def test_testcase_partial_update_test_type_set_then_clear(auth_context, workspace):
    """N-1 (Task 22 review round 2): `update_test_case()` used to check
    ``test_type is not None`` — indistinguishable from "field omitted" — so a
    PATCH with an explicit ``test_type: null`` (the `EnumSelect` widget
    cleared back to "none") returned 200 but silently left the DB column
    unchanged. Regression test for the `_UNSET` sentinel fix (mirrors the
    `custom_fields` pattern in the same function): set -> assert persisted ->
    explicit null -> assert cleared in both the response and a re-GET.
    """
    create_req = _request(
        "post",
        "/api/v1/testcases/",
        auth_context,
        data={"workspace_id": str(workspace.id), "title": "Login test"},
    )
    create_view = TestCaseViewSet.as_view({"post": "create"})
    created = create_view(create_req)
    assert created.status_code == 201
    assert created.data["test_type"] is None

    set_req = _request(
        "patch",
        f"/api/v1/testcases/{created.data['id']}/",
        auth_context,
        data={"test_type": "system"},
    )
    patch_view = TestCaseViewSet.as_view({"patch": "partial_update"})
    set_resp = patch_view(set_req, pk=created.data["id"])
    assert set_resp.status_code == 200
    assert set_resp.data["test_type"] == "system"

    get_view = TestCaseViewSet.as_view({"get": "retrieve"})
    get_req = _request("get", f"/api/v1/testcases/{created.data['id']}/", auth_context)
    assert get_view(get_req, pk=created.data["id"]).data["test_type"] == "system"

    clear_req = _request(
        "patch",
        f"/api/v1/testcases/{created.data['id']}/",
        auth_context,
        data={"test_type": None},
    )
    clear_resp = patch_view(clear_req, pk=created.data["id"])
    assert clear_resp.status_code == 200
    assert clear_resp.data["test_type"] is None

    get_req2 = _request("get", f"/api/v1/testcases/{created.data['id']}/", auth_context)
    refetched = get_view(get_req2, pk=created.data["id"])
    assert refetched.data["test_type"] is None


def test_testcase_create_accepts_and_persists_test_type(auth_context, workspace):
    """#864: the create payload accepts `test_type` (the real `TestCase.
    test_type` column, lowercase `TestCaseType` values) and persists it.

    It is forwarded to `create_test_case()` as the distinct `test_type_value`
    parameter, so the legacy `test_type` mechanism (Title-case
    `artifact.artifact_type` tag, consolidation in #816) is not touched. Before
    #864 this exact payload was rejected with 400.
    """
    http_req = _request(
        "post",
        "/api/v1/testcases/",
        auth_context,
        data={
            "workspace_id": str(workspace.id),
            "title": "Login test",
            "test_type": "system",
        },
    )
    view = TestCaseViewSet.as_view({"post": "create"})
    response = view(http_req)

    assert response.status_code == 201
    assert response.data["test_type"] == "system"

    # Prove persistence through the read path, not just the create response.
    get_req = _request("get", f"/api/v1/testcases/{response.data['id']}/", auth_context)
    get_view = TestCaseViewSet.as_view({"get": "retrieve"})
    refetched = get_view(get_req, pk=response.data["id"])
    assert refetched.data["test_type"] == "system"


def test_testcase_create_rejects_invalid_test_type(auth_context, workspace):
    """#864: the serializer still validates `test_type` against the real
    `TestCaseType` choices, so an unknown value is a 400 instead of silently
    landing as a NULL column.
    """
    http_req = _request(
        "post",
        "/api/v1/testcases/",
        auth_context,
        data={
            "workspace_id": str(workspace.id),
            "title": "Login test",
            "test_type": "functional",
        },
    )
    view = TestCaseViewSet.as_view({"post": "create"})
    response = view(http_req)

    assert response.status_code == 400
    assert response.data["error"]["details"][0]["field"] == "test_type"


def test_testcase_create_with_linked_requirement_id_creates_verifies_link(
    auth_context, workspace
):
    req = RequirementService().create_requirement(
        workspace_id=workspace.id, title="The system shall log in users", ctx=auth_context
    )

    http_req = _request(
        "post",
        "/api/v1/testcases/",
        auth_context,
        data={
            "workspace_id": str(workspace.id),
            "title": "Login test",
            "description": "Verifies login",
            "linked_requirement_id": str(req.id),
        },
    )
    view = TestCaseViewSet.as_view({"post": "create"})
    response = view(http_req)

    assert response.status_code == 201
    # #2351: the response reports the real link state instead of the removed
    # create-time `verifies_link_id` hint.
    assert response.data["linked_requirement_ids"] == [str(req.id)]
    assert "verifies_link_id" not in response.data

    TenantContext.set_tenant(auth_context.tenant_id)
    try:
        links = TraceLink.objects.filter(
            target__artifact_type="Requirement",
            target__requirement__id=req.id,
            link_type="verifies",
        )
        assert links.count() == 1
    finally:
        TenantContext.clear_tenant()


def test_testcase_create_with_unknown_requirement_answers_400(auth_context, workspace):
    """#2351: an unknown target is a field error, not a silent 201."""
    bogus_requirement_id = uuid.uuid4()
    http_req = _request(
        "post",
        "/api/v1/testcases/",
        auth_context,
        data={
            "workspace_id": str(workspace.id),
            "title": "Login test",
            "linked_requirement_id": str(bogus_requirement_id),
        },
    )
    view = TestCaseViewSet.as_view({"post": "create"})
    response = view(http_req)

    assert response.status_code == 400
    assert response.data["error"]["details"][0]["field"] == "linked_requirement_id"
    # The whole create is rolled back with the link.
    assert _test_case_count(auth_context) == 0


def test_reading_a_stored_legacy_row_reports_normalization(auth_context, workspace):
    """Issue #1564: a legacy row is normalised on read and the flag says so."""
    from persistence.models import TestCase

    create_req = _request(
        "post",
        "/api/v1/testcases/",
        auth_context,
        data={"workspace_id": str(workspace.id), "title": "Legacy test"},
    )
    created = TestCaseViewSet.as_view({"post": "create"})(create_req)
    TestCase.objects.filter(id=created.data["id"]).update(
        steps=[{"step": "Open login page", "expected_result": "Page loads"}]
    )

    get_req = _request("get", f"/api/v1/testcases/{created.data['id']}/", auth_context)
    response = TestCaseViewSet.as_view({"get": "retrieve"})(
        get_req, pk=created.data["id"]
    )

    assert response.status_code == 200
    assert response.data["steps_legacy_normalized"] is True
    assert [step["step_type"] for step in response.data["steps"]] == ["when", "then"]


# ---------------------------------------------------------------------------
# #2351 — linked_requirement_id is applied in the write transaction and the
#          response always reports linked_requirement_ids
# ---------------------------------------------------------------------------


def _test_case_count(auth_context: AuthContext) -> int:
    from persistence.models import TestCase

    TenantContext.set_tenant(auth_context.tenant_id)
    try:
        return TestCase.objects.count()
    finally:
        TenantContext.clear_tenant()


def _second_workspace(tenant, name: str):
    TenantContext.set_tenant(tenant.id)
    try:
        return PersistenceWorkspace.objects.create(tenant=tenant, name=name)
    finally:
        TenantContext.clear_tenant()


def _verifies_targets(test_case_id, auth_context: AuthContext) -> set:
    """Requirement ids the stored test case verifies (real DB, tenant-scoped)."""
    from persistence.models import TestCase, TraceLink

    TenantContext.set_tenant(auth_context.tenant_id)
    try:
        tc = TestCase.objects.get(id=test_case_id)
        return set(
            TraceLink.objects.filter(
                source_id=tc.artifact_id,
                link_type="verifies",
                target__requirement__isnull=False,
            ).values_list("target__requirement__id", flat=True)
        )
    finally:
        TenantContext.clear_tenant()


def _create_test_case(auth_context: AuthContext, workspace, **extra):
    data = {"workspace_id": str(workspace.id), "title": "A test case", **extra}
    return TestCaseViewSet.as_view({"post": "create"})(
        _request("post", "/api/v1/testcases/", auth_context, data=data)
    )


def _patch_test_case(auth_context: AuthContext, test_case_id, data: dict):
    return TestCaseViewSet.as_view({"patch": "partial_update"})(
        _request(
            "patch", f"/api/v1/testcases/{test_case_id}/", auth_context, data=data
        ),
        pk=str(test_case_id),
    )


def _requirement(workspace, auth_context, title: str = "Linked requirement"):
    return RequirementService().create_requirement(
        workspace_id=workspace.id, title=title, ctx=auth_context
    )


def test_testcase_create_without_linked_requirement_reports_empty_list(
    auth_context, workspace
):
    response = _create_test_case(auth_context, workspace, title="Unlinked")

    assert response.status_code == 201
    assert response.data["linked_requirement_ids"] == []
    assert _verifies_targets(response.data["id"], auth_context) == set()


def test_testcase_create_with_architecture_element_target_answers_400(
    auth_context, workspace
):
    from application.architecture_service import ArchitectureService

    element = ArchitectureService().create_architecture_element(
        workspace_id=workspace.id, title="Element", ctx=auth_context
    )

    response = _create_test_case(
        auth_context, workspace, linked_requirement_id=str(element.id)
    )

    assert response.status_code == 400
    assert response.data["error"]["details"][0]["field"] == "linked_requirement_id"
    assert _test_case_count(auth_context) == 0


def test_testcase_create_with_cross_workspace_requirement_answers_400(
    auth_context, workspace, tenant
):
    other = _second_workspace(tenant, "n5-rest-other-ws")
    foreign = _requirement(other, auth_context, title="Foreign requirement")

    response = _create_test_case(
        auth_context, workspace, linked_requirement_id=str(foreign.id)
    )

    assert response.status_code == 400
    assert response.data["error"]["details"][0]["field"] == "linked_requirement_id"
    assert _test_case_count(auth_context) == 0


def test_testcase_create_with_outdated_requirement_answers_400(
    auth_context, workspace
):
    req = _requirement(workspace, auth_context, title="Outdated requirement")
    TenantContext.set_tenant(auth_context.tenant_id)
    try:
        req.artifact.lifecycle_status = "outdated"
        req.artifact.save(update_fields=["lifecycle_status", "modified_at"])
    finally:
        TenantContext.clear_tenant()

    response = _create_test_case(
        auth_context, workspace, linked_requirement_id=str(req.id)
    )

    assert response.status_code == 400
    assert response.data["error"]["details"][0]["field"] == "linked_requirement_id"
    assert _test_case_count(auth_context) == 0


def test_testcase_patch_replaces_the_linked_requirement(auth_context, workspace):
    req1 = _requirement(workspace, auth_context, title="Req one")
    req2 = _requirement(workspace, auth_context, title="Req two")
    created = _create_test_case(
        auth_context, workspace, linked_requirement_id=str(req1.id)
    )

    response = _patch_test_case(
        auth_context, created.data["id"], {"linked_requirement_id": str(req2.id)}
    )

    assert response.status_code == 200
    assert response.data["linked_requirement_ids"] == [str(req2.id)]
    assert _verifies_targets(created.data["id"], auth_context) == {req2.id}


def test_testcase_patch_same_requirement_is_idempotent(auth_context, workspace):
    req = _requirement(workspace, auth_context)
    created = _create_test_case(
        auth_context, workspace, linked_requirement_id=str(req.id)
    )
    version = created.data["version"]

    response = _patch_test_case(
        auth_context, created.data["id"], {"linked_requirement_id": str(req.id)}
    )

    assert response.status_code == 200
    assert response.data["version"] == version
    assert _verifies_targets(created.data["id"], auth_context) == {req.id}


def test_testcase_patch_null_removes_and_omitted_keeps(auth_context, workspace):
    req = _requirement(workspace, auth_context)
    created = _create_test_case(
        auth_context, workspace, linked_requirement_id=str(req.id)
    )

    kept = _patch_test_case(auth_context, created.data["id"], {"title": "Renamed"})
    assert kept.status_code == 200
    assert kept.data["linked_requirement_ids"] == [str(req.id)]
    assert _verifies_targets(created.data["id"], auth_context) == {req.id}

    cleared = _patch_test_case(
        auth_context, created.data["id"], {"linked_requirement_id": None}
    )
    assert cleared.status_code == 200
    assert cleared.data["linked_requirement_ids"] == []
    assert _verifies_targets(created.data["id"], auth_context) == set()


def test_testcase_patch_null_on_anchored_edge_answers_409(auth_context, workspace):
    from persistence.models import InlineAnchor

    req = _requirement(workspace, auth_context)
    created = _create_test_case(
        auth_context, workspace, linked_requirement_id=str(req.id)
    )

    TenantContext.set_tenant(auth_context.tenant_id)
    try:
        link = TraceLink.objects.get(
            source_id=created.data["artifact_id"],
            link_type="verifies",
            target__requirement__id=req.id,
        )
        InlineAnchor.unscoped.create(
            tenant_id=auth_context.tenant_id,
            source_artifact_id=created.data["artifact_id"],
            field="description",
            target_artifact_id=req.artifact_id,
            link=link,
            token="[[glossary:00000000-0000-0000-0000-000000000000@1]]",
        )
    finally:
        TenantContext.clear_tenant()

    response = _patch_test_case(
        auth_context, created.data["id"], {"linked_requirement_id": None}
    )

    assert response.status_code == 409
    assert response.data["error"]["code"] == "ANCHORS_PRESENT"
    # Nothing was removed and the test case itself is unchanged.
    assert _verifies_targets(created.data["id"], auth_context) == {req.id}
    assert _test_case_count(auth_context) == 1

    # A replace deletes the anchored edge just like null does: same refusal.
    other = _requirement(workspace, auth_context, title="Other requirement")
    replaced = _patch_test_case(
        auth_context, created.data["id"], {"linked_requirement_id": str(other.id)}
    )
    assert replaced.status_code == 409
    assert replaced.data["error"]["code"] == "ANCHORS_PRESENT"
    assert _verifies_targets(created.data["id"], auth_context) == {req.id}


def test_testcase_patch_null_as_agent_on_own_proposal_answers_403(
    auth_context, workspace, tenant, user
):
    from auth_tenancy.models import ApiKey

    TenantContext.set_tenant(tenant.id)
    try:
        key = ApiKey.objects.create(
            tenant=tenant,
            user=user,
            name="n5-agent",
            key_hash="sha256p1:n5-agent",
            principal_type="agent",
            agent_label="Claude Code",
        )
    finally:
        TenantContext.clear_tenant()
    agent_ctx = AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=("editor",),
        auth_method="test",
        api_key_id=key.id,
        tenant_name="n5-rest-tenant",
        actor_type="agent",
    )
    req = _requirement(workspace, agent_ctx)
    created = _create_test_case(
        agent_ctx, workspace, linked_requirement_id=str(req.id)
    )
    assert created.status_code == 201

    response = _patch_test_case(
        agent_ctx, created.data["id"], {"linked_requirement_id": None}
    )

    assert response.status_code == 403
    assert response.data["error"]["code"] == "PERMISSION_DENIED"
    assert _verifies_targets(created.data["id"], agent_ctx) == {req.id}

    # A replace has to delete the proposal first: same refusal, same rollback.
    other = _requirement(workspace, agent_ctx, title="Other requirement")
    replaced = _patch_test_case(
        agent_ctx, created.data["id"], {"linked_requirement_id": str(other.id)}
    )
    assert replaced.status_code == 403
    assert replaced.data["error"]["code"] == "PERMISSION_DENIED"
    assert _verifies_targets(created.data["id"], agent_ctx) == {req.id}


def test_testcase_detail_and_list_report_linked_requirement_ids(
    auth_context, workspace
):
    req = _requirement(workspace, auth_context)
    linked = _create_test_case(
        auth_context, workspace, title="Linked", linked_requirement_id=str(req.id)
    )
    unlinked = _create_test_case(auth_context, workspace, title="Unlinked")

    detail = TestCaseViewSet.as_view({"get": "retrieve"})(
        _request("get", f"/api/v1/testcases/{linked.data['id']}/", auth_context),
        pk=linked.data["id"],
    )
    assert detail.status_code == 200
    assert detail.data["linked_requirement_ids"] == [str(req.id)]

    listing = TestCaseViewSet.as_view({"get": "list"})(
        _request(
            "get", f"/api/v1/testcases/?workspace_id={workspace.id}", auth_context
        )
    )
    assert listing.status_code == 200
    rows = {row["id"]: row for row in listing.data["results"]}
    assert rows[linked.data["id"]]["linked_requirement_ids"] == [str(req.id)]
    assert rows[unlinked.data["id"]]["linked_requirement_ids"] == []


def test_testcase_list_and_detail_query_count_is_constant(
    auth_context, workspace
):
    """#2351: the link ids are annotated, not loaded per row (N+1 guard)."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    req = _requirement(workspace, auth_context)
    first = _create_test_case(auth_context, workspace, title="First")
    _create_test_case(auth_context, workspace, title="Second")
    list_view = TestCaseViewSet.as_view({"get": "list"})
    detail_view = TestCaseViewSet.as_view({"get": "retrieve"})

    def list_count() -> int:
        with CaptureQueriesContext(connection) as captured:
            response = list_view(
                _request(
                    "get",
                    f"/api/v1/testcases/?workspace_id={workspace.id}",
                    auth_context,
                )
            )
            assert response.status_code == 200
        return len(captured)

    def detail_count(pk: str) -> int:
        with CaptureQueriesContext(connection) as captured:
            response = detail_view(
                _request("get", f"/api/v1/testcases/{pk}/", auth_context), pk=pk
            )
            assert response.status_code == 200
        return len(captured)

    # Warm up lazy caches before the comparison.
    list_count()
    detail_count(first.data["id"])
    baseline_list = list_count()
    baseline_detail = detail_count(first.data["id"])

    _patch_test_case(
        auth_context, first.data["id"], {"linked_requirement_id": str(req.id)}
    )
    list_count()
    detail_count(first.data["id"])

    assert list_count() == baseline_list
    assert detail_count(first.data["id"]) == baseline_detail


def test_testcase_plural_linked_requirement_ids_is_rejected(auth_context, workspace):
    response = _create_test_case(auth_context, workspace, linked_requirement_ids=[])

    assert response.status_code == 400
    assert response.data["error"]["details"][0]["field"] == "linked_requirement_ids"

    created = _create_test_case(auth_context, workspace)
    patched = _patch_test_case(
        auth_context, created.data["id"], {"linked_requirement_ids": []}
    )

    assert patched.status_code == 400
    assert patched.data["error"]["details"][0]["field"] == "linked_requirement_ids"
