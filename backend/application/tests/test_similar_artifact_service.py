from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from application.similar_artifact_service import SimilarArtifactService
from application.base import ValidationError


class _Ctx:
    tenant_id = uuid4()
    user_id = uuid4()


def _hit(hit_id, distance=0.1):
    return SimpleNamespace(id=hit_id, distance=distance)


def _service():
    svc = SimilarArtifactService()
    svc._set_tenant_context = MagicMock()
    return svc


def test_find_similar_requires_workspace_id():
    svc = _service()
    with pytest.raises(ValidationError):
        svc.find_similar(ctx=_Ctx(), workspace_id=None, title="x")
    svc._set_tenant_context.assert_called_once()


def test_find_similar_sets_tenant_context():
    svc = _service()
    ctx = _Ctx()
    with patch("application.similar_artifact_service._safe_embedding", return_value=(None, "embedding_failed")):
        res = svc.find_similar(ctx=ctx, workspace_id=uuid4(), title="Login form")
    svc._set_tenant_context.assert_called_once_with(ctx)
    assert res.degraded is True


def test_find_similar_empty_text_returns_degraded():
    svc = _service()
    res = svc.find_similar(ctx=_Ctx(), workspace_id=uuid4(), title="   ", description="")
    assert res.results == []
    assert res.degraded is True
    assert res.no_reliable_match is True
    assert res.degraded_reason == "empty_query"


def test_find_similar_no_embedding_returns_degraded():
    svc = _service()
    with patch("application.similar_artifact_service._safe_embedding", return_value=(None, "embedding_failed")):
        res = svc.find_similar(ctx=_Ctx(), workspace_id=uuid4(), title="Login form")
    assert res.results == []
    assert res.degraded_reason == "embedding_failed"
    assert res.no_reliable_match is True


def test_find_similar_filters_threshold_marks_duplicate_and_excludes_self():
    svc = _service()
    ws = uuid4()
    keep_id = uuid4()
    drop_id = uuid4()
    self_id = uuid4()

    port = MagicMock()
    port.vector_backend = "qdrant"
    port.degraded = False
    port.degraded_reason = ""
    port.query_similar.return_value = [_hit(keep_id, 0.05), _hit(drop_id, 0.9)]

    row_keep = SimpleNamespace(id=keep_id, title="Login", description="desc", workspace_id=ws, uid="REQ-1", artifact_id=uuid4())
    row_drop = SimpleNamespace(id=drop_id, title="Other", description="x", workspace_id=ws, uid="REQ-2", artifact_id=uuid4())

    with patch("application.similar_artifact_service._safe_embedding", return_value=([0.1, 0.2], "")), \
         patch("application.similar_artifact_service.get_fallback_vector_port", return_value=port), \
         patch("application.similar_artifact_service.serves_from_fallback", return_value=False), \
         patch("application.vector_port._hydrate_rows", return_value={keep_id: row_keep, drop_id: row_drop}):
        res = svc.find_similar(
            ctx=_Ctx(), workspace_id=ws, title="Login", artifact_type="Requirement",
            artifact_id=self_id,
            min_score=0.5, duplicate_threshold=0.9, include_memory=False,
        )

    # exclude_id defaults to artifact_id
    assert port.query_similar.call_args.kwargs["exclude_id"] == self_id
    assert len(res.results) == 1
    assert res.results[0].id == str(keep_id)
    assert res.results[0].is_possible_duplicate is True
    assert res.results[0].similarity_raw == pytest.approx(0.95)
    assert res.no_reliable_match is False


def test_find_similar_degraded_port_propagates_reason():
    svc = _service()
    ws = uuid4()
    port = MagicMock()
    port.vector_backend = "qdrant"
    port.degraded = True
    port.degraded_reason = "qdrant_unavailable"
    port.query_similar.return_value = []

    with patch("application.similar_artifact_service._safe_embedding", return_value=([0.1, 0.2], "")), \
         patch("application.similar_artifact_service.get_fallback_vector_port", return_value=port):
        res = svc.find_similar(
            ctx=_Ctx(), workspace_id=ws, title="Login", artifact_type="Requirement", include_memory=False,
        )

    assert res.results == []
    assert res.degraded is True
    assert res.degraded_reason == "qdrant_unavailable"
    assert res.no_reliable_match is True


def test_find_similar_invalid_min_score_raises():
    svc = _service()
    with pytest.raises(ValidationError):
        svc.find_similar(ctx=_Ctx(), workspace_id=uuid4(), title="x", min_score=1.5)
