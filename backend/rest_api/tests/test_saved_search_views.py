from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from rest_framework.test import APIRequestFactory

from rest_api.views_io import SearchViewSet


def _ctx_req(method: str, path: str, payload=None, params=None):
    from auth_tenancy.context import AuthContext, AuthMethod

    factory = APIRequestFactory()
    if method == "get":
        req = factory.get(path, params or {})
    elif method == "post":
        req = factory.post(path, payload or {}, format="json")
    elif method == "delete":
        req = factory.delete(path, payload or {}, format="json")
    else:
        raise ValueError(method)
    req.auth_context = AuthContext(
        user_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        active_roles=("admin",),
        auth_method=AuthMethod.API_KEY,
    )
    return req


def test_saved_search_create_and_list():
    ws = str(uuid.uuid4())
    svc = MagicMock()
    svc.create.return_value = {"id": "s1", "name": "Mine", "params": {"q": "login"}, "workspace_id": ws, "visibility": "private"}
    svc.list.return_value = [svc.create.return_value]

    with (
        patch("rest_api.views_io.get_auth_context", return_value=SimpleNamespace(user_id=uuid.uuid4(), tenant_id=uuid.uuid4(), active_roles=("admin",))),
        patch("application.saved_search_service.SavedSearchService", return_value=svc),
    ):
        create_req = _ctx_req("post", "/api/v1/search/saved/", {"workspace_id": ws, "name": "Mine", "params": {"q": "login"}})
        create_resp = SearchViewSet.as_view({"post": "saved"})(create_req)
        assert create_resp.status_code == 201
        assert create_resp.data["name"] == "Mine"

        list_req = _ctx_req("get", "/api/v1/search/saved/", params={"workspace_id": ws})
        list_resp = SearchViewSet.as_view({"get": "saved"})(list_req)
        assert list_resp.status_code == 200
        assert list_resp.data["total_count"] == 1
        assert list_resp.data["results"][0]["id"] == "s1"


def test_saved_search_get_and_delete():
    ws = str(uuid.uuid4())
    sid = str(uuid.uuid4())
    svc = MagicMock()
    svc.get.return_value = {"id": sid, "name": "Mine", "params": {"q": "x"}, "workspace_id": ws}

    with (
        patch("rest_api.views_io.get_auth_context", return_value=SimpleNamespace(user_id=uuid.uuid4(), tenant_id=uuid.uuid4(), active_roles=("admin",))),
        patch("application.saved_search_service.SavedSearchService", return_value=svc),
    ):
        get_req = _ctx_req("get", f"/api/v1/search/saved/{sid}/", params={"workspace_id": ws})
        get_resp = SearchViewSet.as_view({"get": "saved_detail"})(get_req, saved_id=sid)
        assert get_resp.status_code == 200
        assert get_resp.data["id"] == sid

        del_req = _ctx_req("delete", f"/api/v1/search/saved/{sid}/", {"workspace_id": ws})
        del_resp = SearchViewSet.as_view({"delete": "saved_detail"})(del_req, saved_id=sid)
        assert del_resp.status_code == 204
        svc.delete.assert_called_once()
