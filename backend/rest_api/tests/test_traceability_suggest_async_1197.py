"""Issue #1197 — REST async trigger + poll for ``suggest-links``.

Covers ``POST /api/v1/workspaces/<ws>/traceability/suggest-links/?async=true``
(202 + task_id, mirroring requirement_bundle's async branch) and
``GET /api/v1/traceability/suggest-links-status/<task_id>/`` (tenant-scoped
poll, ADR-03). The RBAC fence is unchanged: the dispatch rides on the same POST
view (WRITE-gated), and only the GET poll is added for readers.
"""
from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import pytest
from django.core.cache import cache
from rest_framework.test import APIClient

from application.traceability_suggest_service import TraceabilitySuggestService
from auth_tenancy.models import ROLE_EDITOR, ROLE_VIEWER, UserRole
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Tenant, User, Workspace

_SUGGEST_URL = "/api/v1/workspaces/{ws}/traceability/suggest-links/"
_STATUS_URL = "/api/v1/traceability/suggest-links-status/{task_id}/"


def _login(username: str, password: str) -> APIClient:
    client = APIClient()
    login = client.post(
        "/api/v1/auth/login/",
        {"username": username, "password": password},
        format="json",
    )
    assert login.status_code == 200, login.content
    authed = APIClient()
    authed.credentials(HTTP_AUTHORIZATION=f"Bearer {login.json()['token']}")
    return authed


@pytest.fixture
def viewer_client(tenant: Tenant, workspace: Workspace) -> APIClient:
    """A same-tenant user holding only VIEWER in *workspace* (READ, not WRITE)."""
    user = User.objects.create(
        username="suggestlinksviewer",
        email="suggestlinksviewer@t.test",
        tenant=tenant,
    )
    user.set_password("hunter2pass")
    user.save(update_fields=["password"])
    set_request_tenant(tenant.id)
    try:
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=ROLE_VIEWER
        )
    finally:
        clear_request_tenant()
    return _login("suggestlinksviewer", "hunter2pass")


@pytest.fixture
def editor_client(tenant: Tenant, workspace: Workspace) -> APIClient:
    """A same-tenant user holding EDITOR in *workspace* (human write access)."""
    user = User.objects.create(
        username="suggestlinkseditor",
        email="suggestlinkseditor@t.test",
        tenant=tenant,
    )
    user.set_password("hunter2pass")
    user.save(update_fields=["password"])
    set_request_tenant(tenant.id)
    try:
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=ROLE_EDITOR
        )
    finally:
        clear_request_tenant()
    return _login("suggestlinkseditor", "hunter2pass")


@pytest.fixture
def other_tenant_authed_client() -> APIClient:
    other = Tenant.objects.create(
        name="Other SuggestLinks Tenant",
        slug=f"other-suggest-links-{uuid.uuid4().hex[:8]}",
        is_active=True,
    )
    set_request_tenant(other.id)
    try:
        other_ws = Workspace.objects.create(
            tenant=other, name="Other SuggestLinks WS", preset={"name": "extended"}
        )
        user = User.objects.create(
            username="othersuggestlinks",
            email="othersuggestlinks@t.test",
            tenant=other,
        )
        user.set_password("hunter2pass")
        user.save(update_fields=["password"])
        UserRole.objects.create(
            tenant=other, user=user, workspace=other_ws, role="admin"
        )
    finally:
        clear_request_tenant()
    return _login("othersuggestlinks", "hunter2pass")


@pytest.mark.django_db
class TestSuggestLinksAsyncTrigger:
    def test_async_true_returns_202_with_task_id(
        self, authed_client: APIClient, workspace: Workspace
    ) -> None:
        with patch.object(
            TraceabilitySuggestService, "suggest_links_async", return_value="task-1"
        ) as dispatch:
            resp = authed_client.post(
                _SUGGEST_URL.format(ws=workspace.id) + "?async=true"
            )

        assert resp.status_code == 202
        assert resp.json() == {"task_id": "task-1"}
        dispatch.assert_called_once()

    def test_broker_not_configured_returns_503(
        self, authed_client: APIClient, workspace: Workspace
    ) -> None:
        stub = {"error": {"code": "BROKER_NOT_CONFIGURED", "message": "no broker"}}
        with patch.object(
            TraceabilitySuggestService, "suggest_links_async", return_value=stub
        ):
            resp = authed_client.post(
                _SUGGEST_URL.format(ws=workspace.id) + "?async=true"
            )

        assert resp.status_code == 503

    def test_omitting_async_stays_synchronous(
        self, authed_client: APIClient, workspace: Workspace
    ) -> None:
        fake = MagicMock()
        fake.to_dict.return_value = {"tier": "standard", "suggestions": []}
        with patch.object(
            TraceabilitySuggestService, "suggest_links", return_value=fake
        ) as sync_call, patch.object(
            TraceabilitySuggestService, "suggest_links_async"
        ) as async_call:
            resp = authed_client.post(_SUGGEST_URL.format(ws=workspace.id))

        assert resp.status_code == 200
        assert resp.json() == {"tier": "standard", "suggestions": []}
        sync_call.assert_called_once()
        async_call.assert_not_called()

    def test_viewer_cannot_trigger_the_async_dispatch(
        self, viewer_client: APIClient, workspace: Workspace
    ) -> None:
        """RBAC fence unchanged: dispatching is a POST, so it needs WRITE."""
        with patch.object(
            TraceabilitySuggestService, "suggest_links_async"
        ) as dispatch:
            resp = viewer_client.post(
                _SUGGEST_URL.format(ws=workspace.id) + "?async=true"
            )

        assert resp.status_code == 403
        dispatch.assert_not_called()


@pytest.mark.django_db
class TestSuggestLinksStatusView:
    def test_unknown_task_id_returns_not_found(self, authed_client: APIClient) -> None:
        resp = authed_client.get(_STATUS_URL.format(task_id="never-dispatched"))

        assert resp.status_code == 200
        assert resp.json() == {
            "task_id": "never-dispatched",
            "status": "not_found",
            "result": None,
            "error": None,
        }

    def test_same_tenant_poll_reaches_the_real_status(
        self, authed_client: APIClient, tenant: Tenant
    ) -> None:
        from application.traceability_suggest_service import (
            _TASK_TENANT_CACHE_PREFIX,
        )
        from llm_adapter.dispatcher import AsyncTaskDispatcher, TaskStatusResult

        cache.set(f"{_TASK_TENANT_CACHE_PREFIX}:own-task", str(tenant.id))
        payload = {"tier": "standard", "suggestions": []}

        with patch.object(
            AsyncTaskDispatcher,
            "get_task_status",
            return_value=TaskStatusResult(
                task_id="own-task", status="done", result=payload
            ),
        ):
            resp = authed_client.get(_STATUS_URL.format(task_id="own-task"))

        assert resp.status_code == 200
        assert resp.json() == {
            "task_id": "own-task",
            "status": "done",
            "result": payload,
            "error": None,
        }

    def test_cross_tenant_poll_is_not_found_and_never_reads_the_backend(
        self,
        other_tenant_authed_client: APIClient,
        tenant: Tenant,
    ) -> None:
        from application.traceability_suggest_service import (
            _TASK_TENANT_CACHE_PREFIX,
        )
        from llm_adapter.dispatcher import AsyncTaskDispatcher

        cache.set(f"{_TASK_TENANT_CACHE_PREFIX}:foreign-task", str(tenant.id))

        with patch.object(AsyncTaskDispatcher, "get_task_status") as get_status:
            resp = other_tenant_authed_client.get(
                _STATUS_URL.format(task_id="foreign-task")
            )

        assert resp.status_code == 200
        assert resp.json()["status"] == "not_found"
        get_status.assert_not_called()


@pytest.mark.django_db
class TestSuggestLinksHumanTriggerPolicy2733:
    """Issue #2733: normal human REST/UI flows may trigger the capability.

    The endpoint remains WRITE-gated by DRF/RBAC. The service policy admits a
    human workspace writer while unauthenticated callers, viewers and foreign
    workspaces stay denied. Suggestion accept/reject remains a separate,
    human-only surface covered by ``test_suggestion_views.py``.
    """

    def test_sync_admin_trigger_succeeds(
        self, authed_client: APIClient, workspace: Workspace
    ) -> None:
        fake = MagicMock()
        fake.to_dict.return_value = {"tier": "standard", "suggestions": []}
        with patch.object(
            TraceabilitySuggestService, "suggest_links", return_value=fake
        ) as sync_call:
            resp = authed_client.post(_SUGGEST_URL.format(ws=workspace.id))

        assert resp.status_code == 200, resp.content
        assert resp.json() == {"tier": "standard", "suggestions": []}
        sync_call.assert_called_once()
        ctx = sync_call.call_args.args[1]
        assert ctx.api_key_id is None
        assert "admin" in ctx.active_roles

    def test_async_admin_trigger_dispatches(
        self, authed_client: APIClient, workspace: Workspace
    ) -> None:
        with patch.object(
            TraceabilitySuggestService,
            "suggest_links_async",
            return_value="task-2733",
        ) as async_call:
            resp = authed_client.post(
                _SUGGEST_URL.format(ws=workspace.id) + "?async=true"
            )

        assert resp.status_code == 202, resp.content
        assert resp.json() == {"task_id": "task-2733"}
        async_call.assert_called_once()
        ctx = async_call.call_args.args[1]
        assert ctx.api_key_id is None
        assert "admin" in ctx.active_roles

    def test_sync_viewer_is_denied(
        self, viewer_client: APIClient, workspace: Workspace
    ) -> None:
        from application.base import PermissionDeniedError

        with patch.object(
            TraceabilitySuggestService,
            "suggest_links",
            side_effect=PermissionDeniedError("write access required"),
        ) as sync_call:
            resp = viewer_client.post(_SUGGEST_URL.format(ws=workspace.id))

        assert resp.status_code == 403, resp.content
        assert resp.json()["error"]["code"] == "PERMISSION_DENIED"
        # The view-level role gate refuses a viewer before any service call.
        assert not sync_call.called

    def test_unauthenticated_request_is_denied(
        self, workspace: Workspace
    ) -> None:
        with patch.object(TraceabilitySuggestService, "suggest_links") as sync_call:
            resp = APIClient().post(_SUGGEST_URL.format(ws=workspace.id))

        assert resp.status_code == 401, resp.content
        sync_call.assert_not_called()

    def test_foreign_workspace_is_denied_or_hidden(
        self,
        other_tenant_authed_client: APIClient,
        workspace: Workspace,
    ) -> None:
        from application.base import NotFoundError

        with patch.object(
            TraceabilitySuggestService,
            "suggest_links",
            side_effect=NotFoundError("workspace not found"),
        ) as sync_call:
            resp = other_tenant_authed_client.post(
                _SUGGEST_URL.format(ws=workspace.id)
            )

        assert resp.status_code in {403, 404}, resp.content
        assert sync_call.called

    def test_sync_viewer_denied_by_real_policy_path(
        self, viewer_client: APIClient, workspace: Workspace
    ) -> None:
        """Non-mocked policy path: the real service policy denies a human viewer.

        Unlike ``test_sync_viewer_is_denied`` (which patches the service to
        raise and only proves view-to-error mapping), this exercises the real
        #2733 execution policy before any audit/LLM work.
        """
        resp = viewer_client.post(_SUGGEST_URL.format(ws=workspace.id))

        assert resp.status_code == 403, resp.content
        assert resp.json()["error"]["code"] == "PERMISSION_DENIED"

    def test_sync_human_editor_passes_real_policy_path(
        self, editor_client: APIClient, workspace: Workspace
    ) -> None:
        """Non-mocked policy path: a human editor passes #2733 policy.

        The real service policy authorizes the editor; audit is stubbed so the
        test stays fast and does not need an LLM provider.
        """
        fake_report = MagicMock()
        fake_report.findings = []
        fake_report.tier = "standard"
        fake_report.truncated = False
        fake_report.total_findings_available = 0

        with patch("application.traceability_suggest_service.AuditService") as audit_cls:
            audit_cls.return_value.run_audit.return_value = fake_report
            resp = editor_client.post(_SUGGEST_URL.format(ws=workspace.id))

        assert resp.status_code == 200, resp.content
        body = resp.json()
        assert body["tier"] == "standard"
        assert body["suggestions"] == []
        assert body["counts"]["eligible_findings"] == 0
        # Policy passed and the real service reached the audit stage.
        audit_cls.return_value.run_audit.assert_called_once()

    def test_sync_human_admin_passes_real_policy_path(
        self, authed_client: APIClient, workspace: Workspace
    ) -> None:
        """Non-mocked policy path: a human admin passes #2733 policy.

        Complements the editor case: both human write roles are admitted by the
        real service policy (audit stubbed).
        """
        fake_report = MagicMock()
        fake_report.findings = []
        fake_report.tier = "standard"
        fake_report.truncated = False
        fake_report.total_findings_available = 0

        with patch("application.traceability_suggest_service.AuditService") as audit_cls:
            audit_cls.return_value.run_audit.return_value = fake_report
            resp = authed_client.post(_SUGGEST_URL.format(ws=workspace.id))

        assert resp.status_code == 200, resp.content
        body = resp.json()
        assert body["suggestions"] == []
        assert body["counts"]["eligible_findings"] == 0
        audit_cls.return_value.run_audit.assert_called_once()
