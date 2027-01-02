"""Regression test for REST-03: GET /api/v1/search/ without workspace_id.

Before the fix, a missing ``workspace_id`` silently returned an empty result
set with HTTP 200 instead of a 400 validation error, hiding a client-side
mistake (e.g. B009 in the SysEng 2.0 test report).
"""
from __future__ import annotations

import uuid

from rest_framework.test import APIRequestFactory

from rest_api.views import SearchViewSet


def _search_request(params: dict | None = None):
    from auth_tenancy.context import AuthContext, AuthMethod

    factory = APIRequestFactory()
    url = "/api/v1/search/"
    if params:
        query_string = "&".join(f"{k}={v}" for k, v in params.items())
        req = factory.get(f"{url}?{query_string}")
    else:
        req = factory.get(url)
    req.auth_context = AuthContext(
        user_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        active_roles=("admin",),
        auth_method=AuthMethod.BEARER_TOKEN,
    )
    return req


def test_search_without_workspace_id_returns_400() -> None:
    req = _search_request(params={"q": "foo"})
    view = SearchViewSet.as_view({"get": "list"})
    response = view(req)
    assert response.status_code == 400


def test_search_without_workspace_id_and_without_query_returns_400() -> None:
    req = _search_request()
    view = SearchViewSet.as_view({"get": "list"})
    response = view(req)
    assert response.status_code == 400


def test_search_with_workspace_id_but_empty_query_returns_400() -> None:
    """Issue #460 finding 3 reversed this case.

    It used to answer 200 with an empty result set on the reading that "no
    query, no matches" is not an error. In practice that made a client bug —
    sending ``?search=`` instead of the documented ``?q=`` — indistinguishable
    from a genuine zero-hit search: the caller got ``query: ""`` and no
    results for a query the server never ran. ``q`` is required, so a missing
    one is now reported as such.
    """
    req = _search_request(params={"workspace_id": str(uuid.uuid4())})
    view = SearchViewSet.as_view({"get": "list"})
    response = view(req)
    assert response.status_code == 400
    assert response.data["error"]["message"] == "q is required"


# ---------------------------------------------------------------------------
# Issue #2103: min_score reachability + mode_used on the wire
# ---------------------------------------------------------------------------


def _run_search(params: dict, *, result=None):
    """Call the view with a mocked service and return (response, service).

    The frontend's relevance floor is only meaningful if REST forwards it: the
    service has accepted ``min_score`` since #1170, but the view never parsed
    the parameter, so a client-sent floor was silently dropped.
    """
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch

    from application.search_service import SearchResult

    if result is None:
        result = SearchResult(
            results=[], total_count=0, page=1, limit=20, query="", mode_used="keyword"
        )
    req = _search_request(params=params)
    service = MagicMock()
    service.search.return_value = result
    with (
        patch(
            "rest_api.views_io.get_auth_context",
            return_value=SimpleNamespace(
                user_id=uuid.uuid4(), tenant_id=uuid.uuid4(), active_roles=("admin",)
            ),
        ),
        patch("rest_api.views_io.SearchService", return_value=service),
    ):
        response = SearchViewSet.as_view({"get": "list"})(req)
    return response, service


def test_rows_publish_similarity_raw() -> None:
    """Issue #2260: each row carries the unclamped cosine similarity beside
    the absolute relevance score, so a client can calibrate its own floor."""
    from application.search_service import SearchHit, SearchResult

    result = SearchResult(
        results=[
            SearchHit(
                id=str(uuid.uuid4()),
                artifact_type="Requirement",
                title="Semantic hit",
                description="",
                relevance_score=0.0,
                workspace_id=str(uuid.uuid4()),
                similarity_raw=-0.2,
            )
        ],
        total_count=1,
        page=1,
        limit=20,
    )
    response, _service = _run_search(
        {"q": "zzzunsinn", "workspace_id": str(uuid.uuid4())}, result=result
    )

    assert response.status_code == 200
    assert response.data["results"][0]["relevance_score"] == 0.0
    assert response.data["results"][0]["similarity_raw"] == -0.2


def test_min_score_is_forwarded_to_the_service() -> None:
    response, service = _run_search(
        {"q": "zzzunsinn", "workspace_id": str(uuid.uuid4()), "min_score": "0.25"}
    )
    assert response.status_code == 200
    assert service.search.call_args.kwargs["min_score"] == 0.25


def test_min_score_defaults_to_the_server_floor() -> None:
    """Issue #2260: an absent ``min_score`` is forwarded as ``None`` so the
    service applies its configured semantic floor. An explicit ``0`` still
    disables filtering (see the min_score=0 forwarding test below)."""
    response, service = _run_search({"q": "zzzunsinn", "workspace_id": str(uuid.uuid4())})
    assert response.status_code == 200
    assert service.search.call_args.kwargs["min_score"] is None


def test_min_score_zero_is_forwarded_verbatim() -> None:
    response, service = _run_search(
        {"q": "zzzunsinn", "workspace_id": str(uuid.uuid4()), "min_score": "0"}
    )
    assert response.status_code == 200
    assert service.search.call_args.kwargs["min_score"] == 0.0


def test_mode_used_is_reported_separately_from_the_requested_mode() -> None:
    from application.search_service import SearchResult

    response, _service = _run_search(
        {"q": "zzzunsinn", "workspace_id": str(uuid.uuid4()), "mode": "hybrid"},
        result=SearchResult(
            results=[], total_count=0, page=1, limit=20, query="", mode_used="keyword"
        ),
    )
    assert response.status_code == 200
    assert response.data["mode"] == "hybrid"
    assert response.data["mode_used"] == "keyword"


def test_non_numeric_min_score_returns_400() -> None:
    response, service = _run_search(
        {"q": "zzzunsinn", "workspace_id": str(uuid.uuid4()), "min_score": "high"}
    )
    assert response.status_code == 400
    service.search.assert_not_called()


def test_out_of_range_min_score_returns_400() -> None:
    for value in ("-0.1", "1.5", "nan", "inf"):
        response, service = _run_search(
            {"q": "zzzunsinn", "workspace_id": str(uuid.uuid4()), "min_score": value}
        )
        assert response.status_code == 400, value
        service.search.assert_not_called()


def _similar_request(payload: dict):
    from auth_tenancy.context import AuthContext, AuthMethod

    factory = APIRequestFactory()
    req = factory.post("/api/v1/search/similar/", payload, format="json")
    req.auth_context = AuthContext(
        user_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        active_roles=("admin",),
        auth_method=AuthMethod.BEARER_TOKEN,
    )
    return req


def _run_similar(payload: dict, *, result=None, side_effect=None):
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch

    from application.similar_artifact_service import SimilarArtifactHit, SimilarArtifactResult

    if result is None and side_effect is None:
        result = SimilarArtifactResult(
            results=[
                SimilarArtifactHit(
                    id="r1",
                    artifact_type="Requirement",
                    title="Req 1",
                    description="desc",
                    workspace_id="w1",
                    relevance_score=0.9,
                    similarity_raw=0.9,
                    uid="REQ-1",
                    artifact_id="a1",
                    is_possible_duplicate=True,
                    explain={"semantic": {"score": 0.9}},
                )
            ],
            total_count=1,
            min_score_applied=0.35,
            duplicate_threshold=0.85,
            vector_backend="qdrant",
            degraded=False,
            degraded_reason="",
            no_reliable_match=False,
            related_memory=[{"id": "m1", "content": "prior decision", "scope": "workspace"}],
        )
    req = _similar_request(payload)
    service = MagicMock()
    if side_effect is not None:
        service.find_similar.side_effect = side_effect
    else:
        service.find_similar.return_value = result
    with (
        patch(
            "rest_api.views_io.get_auth_context",
            return_value=SimpleNamespace(
                user_id=uuid.uuid4(), tenant_id=uuid.uuid4(), active_roles=("admin",)
            ),
        ),
        patch("application.similar_artifact_service.SimilarArtifactService", return_value=service),
    ):
        response = SearchViewSet.as_view({"post": "similar"})(req)
    return response, service


def test_search_similar_returns_candidates() -> None:
    response, service = _run_similar(
        {"workspace_id": str(uuid.uuid4()), "title": "Login form", "description": "User signs in"}
    )
    assert response.status_code == 200
    assert response.data["no_reliable_match"] is False
    assert response.data["results"][0]["id"] == "r1"
    assert response.data["results"][0]["artifact_type"] == "Requirement"
    assert response.data["results"][0]["relevance_score"] == 0.9
    assert response.data["results"][0]["similarity_raw"] == 0.9
    assert response.data["results"][0]["is_possible_duplicate"] is True
    assert response.data["results"][0]["uid"] == "REQ-1"
    assert response.data["duplicate_threshold"] == 0.85
    assert response.data["min_score_applied"] == 0.35
    assert response.data["related_memory"][0]["id"] == "m1"
    kwargs = service.find_similar.call_args.kwargs
    assert kwargs["title"] == "Login form"
    assert kwargs["description"] == "User signs in"


def test_search_similar_invalid_limit_returns_400() -> None:
    ws = str(uuid.uuid4())
    for bad in ["abc", 0, 51, -1, 1.5, True]:
        response, service = _run_similar({"workspace_id": ws, "title": "x", "limit": bad})
        assert response.status_code == 400, bad
        assert response.data["error"]["code"] == "VALIDATION_ERROR"
        service.find_similar.assert_not_called()


def test_search_similar_invalid_min_score_returns_400() -> None:
    ws = str(uuid.uuid4())
    for bad in ["nope", -0.1, 1.1, "nan", "inf"]:
        response, service = _run_similar({"workspace_id": ws, "title": "x", "min_score": bad})
        assert response.status_code == 400, bad
        assert response.data["error"]["code"] == "VALIDATION_ERROR"
        service.find_similar.assert_not_called()


def test_search_similar_invalid_duplicate_threshold_returns_400() -> None:
    ws = str(uuid.uuid4())
    for bad in ["nope", -1, 2]:
        response, service = _run_similar(
            {"workspace_id": ws, "title": "x", "duplicate_threshold": bad}
        )
        assert response.status_code == 400, bad
        assert response.data["error"]["code"] == "VALIDATION_ERROR"
        service.find_similar.assert_not_called()


def test_search_similar_permission_error_returns_403() -> None:
    from application.base import PermissionDeniedError

    response, _service = _run_similar(
        {"workspace_id": str(uuid.uuid4()), "title": "x"},
        side_effect=PermissionDeniedError("no access"),
    )
    assert response.status_code == 403


def test_search_similar_excludes_self_and_forwards_params() -> None:
    ws = str(uuid.uuid4())
    artifact_id = str(uuid.uuid4())
    exclude_id = str(uuid.uuid4())
    response, service = _run_similar(
        {
            "workspace_id": ws,
            "artifact_id": artifact_id,
            "exclude_artifact_id": exclude_id,
            "title": "t",
            "limit": 7,
            "min_score": 0.4,
            "duplicate_threshold": 0.9,
            "include_memory": False,
        }
    )
    assert response.status_code == 200
    kwargs = service.find_similar.call_args.kwargs
    assert str(kwargs["workspace_id"]) == ws
    assert str(kwargs["artifact_id"]) == artifact_id
    assert str(kwargs["exclude_artifact_id"]) == exclude_id
    assert kwargs["limit"] == 7
    assert kwargs["min_score"] == 0.4
    assert kwargs["duplicate_threshold"] == 0.9
    assert kwargs["include_memory"] is False


def test_search_similar_degraded_no_match_response() -> None:
    from application.similar_artifact_service import SimilarArtifactResult

    result = SimilarArtifactResult(
        results=[],
        total_count=0,
        min_score_applied=0.35,
        duplicate_threshold=0.85,
        vector_backend="none",
        degraded=True,
        degraded_reason="embedding_failed",
        no_reliable_match=True,
        related_memory=[],
    )
    response, _service = _run_similar(
        {"workspace_id": str(uuid.uuid4()), "title": "x"}, result=result
    )
    assert response.status_code == 200
    assert response.data["degraded"] is True
    assert response.data["degraded_reason"] == "embedding_failed"
    assert response.data["no_reliable_match"] is True
    assert response.data["results"] == []
