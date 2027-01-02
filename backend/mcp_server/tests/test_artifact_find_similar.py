from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from auth_tenancy.context import AuthContext, AuthMethod
from mcp_server.tools.cross_cutting import CrossCuttingToolGroup
from mcp_server.tools.cross_cutting_schemas import _TOOL_SCHEMAS


def _ctx():
    return AuthContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        active_roles=("admin",),
        auth_method=AuthMethod.API_KEY,
    )


def test_artifact_find_similar_schema_registered():
    names = {s["name"] for s in _TOOL_SCHEMAS}
    assert "artifact.find_similar" in names
    schema = next(s for s in _TOOL_SCHEMAS if s["name"] == "artifact.find_similar")
    props = schema["inputSchema"]["properties"]
    assert "workspace_id" in props
    assert "artifact_id" in props
    assert "title" in props
    assert "duplicate_threshold" in props
    assert schema["inputSchema"]["required"] == ["workspace_id"]


def test_artifact_find_similar_happy_path_forwards_and_maps_result():
    from application.similar_artifact_service import SimilarArtifactHit, SimilarArtifactResult

    svc = MagicMock()
    svc.find_similar.return_value = SimilarArtifactResult(
        results=[
            SimilarArtifactHit(
                id="r1",
                artifact_type="Requirement",
                title="Req 1",
                description="desc",
                workspace_id="w1",
                relevance_score=0.91,
                similarity_raw=0.91,
                uid="REQ-1",
                artifact_id="a1",
                is_possible_duplicate=True,
                explain={"semantic": {"score": 0.91}},
            )
        ],
        total_count=1,
        min_score_applied=0.35,
        duplicate_threshold=0.85,
        vector_backend="qdrant",
        degraded=False,
        degraded_reason="",
        no_reliable_match=False,
        related_memory=[{"id": "m1", "content": "prior", "scope": "workspace"}],
    )
    group = CrossCuttingToolGroup()
    ws = str(uuid4())
    with patch("application.similar_artifact_service.SimilarArtifactService", return_value=svc):
        res = group._handle_artifact_find_similar(
            params={"workspace_id": ws, "title": "Login", "description": "form"},
            auth_context=_ctx(),
            api_key="reqlo_x",
        )
    assert res.success is True
    assert res.data["no_reliable_match"] is False
    assert res.data["results"][0]["id"] == "r1"
    assert res.data["results"][0]["is_possible_duplicate"] is True
    assert res.data["related_memory"][0]["id"] == "m1"
    kwargs = svc.find_similar.call_args.kwargs
    assert str(kwargs["workspace_id"]) == ws
    assert kwargs["title"] == "Login"


def test_artifact_find_similar_excludes_self_and_forwards_ids():
    from application.similar_artifact_service import SimilarArtifactResult

    svc = MagicMock()
    svc.find_similar.return_value = SimilarArtifactResult(
        results=[],
        total_count=0,
        min_score_applied=0.35,
        duplicate_threshold=0.85,
        vector_backend="qdrant",
        degraded=False,
        degraded_reason="",
        no_reliable_match=True,
        related_memory=[],
    )
    group = CrossCuttingToolGroup()
    ws = str(uuid4())
    artifact_id = str(uuid4())
    exclude_id = str(uuid4())
    with patch("application.similar_artifact_service.SimilarArtifactService", return_value=svc):
        res = group._handle_artifact_find_similar(
            params={
                "workspace_id": ws,
                "artifact_id": artifact_id,
                "exclude_artifact_id": exclude_id,
                "query_text": "text",
            },
            auth_context=_ctx(),
            api_key="reqlo_x",
        )
    assert res.success is True
    kwargs = svc.find_similar.call_args.kwargs
    assert str(kwargs["artifact_id"]) == artifact_id
    assert str(kwargs["exclude_artifact_id"]) == exclude_id
    assert kwargs["query_text"] == "text"


def test_artifact_find_similar_invalid_params_rejected():
    group = CrossCuttingToolGroup()
    ws = str(uuid4())
    # missing source
    with pytest.raises(Exception) as ei:
        group._handle_artifact_find_similar(params={"workspace_id": ws}, auth_context=_ctx(), api_key="k")
    assert "Provide at least one" in str(ei.value)

    # bad limit
    with pytest.raises(Exception) as ei:
        group._handle_artifact_find_similar(
            params={"workspace_id": ws, "title": "x", "limit": 0}, auth_context=_ctx(), api_key="k"
        )
    assert "limit" in str(ei.value)

    # bad min_score
    with pytest.raises(Exception) as ei:
        group._handle_artifact_find_similar(
            params={"workspace_id": ws, "title": "x", "min_score": 2}, auth_context=_ctx(), api_key="k"
        )
    assert "min_score" in str(ei.value)

    # bad duplicate_threshold
    with pytest.raises(Exception) as ei:
        group._handle_artifact_find_similar(
            params={"workspace_id": ws, "title": "x", "duplicate_threshold": "bad"}, auth_context=_ctx(), api_key="k"
        )
    assert "duplicate_threshold" in str(ei.value)


def test_artifact_find_similar_degraded_no_match_maps_result():
    from application.similar_artifact_service import SimilarArtifactResult

    svc = MagicMock()
    svc.find_similar.return_value = SimilarArtifactResult(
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
    group = CrossCuttingToolGroup()
    with patch("application.similar_artifact_service.SimilarArtifactService", return_value=svc):
        res = group._handle_artifact_find_similar(
            params={"workspace_id": str(uuid4()), "title": "x"},
            auth_context=_ctx(),
            api_key="reqlo_x",
        )
    assert res.success is True
    assert res.data["degraded"] is True
    assert res.data["degraded_reason"] == "embedding_failed"
    assert res.data["no_reliable_match"] is True
    assert res.data["results"] == []
