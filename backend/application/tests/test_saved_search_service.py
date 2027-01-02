from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from application.base import PermissionDeniedError, ValidationError
from application.saved_search_service import SavedSearchService, _normalize_params


class _Ctx:
    tenant_id = uuid4()
    user_id = uuid4()

    def has_role(self, role):
        return role == "admin"


def test_normalize_params_filters_unknown_keys_and_aliases():
    out = _normalize_params({"query": "x", "artifact_type": "Requirement", "unknown": 1, "has_links": True})
    assert out["q"] == "x"
    assert out["type_filter"] == "Requirement"
    assert "unknown" not in out
    assert out["has_links"] is True


def test_create_rejects_empty_name():
    svc = SavedSearchService()
    svc._set_tenant_context = MagicMock()
    svc._workspace = MagicMock(return_value=SimpleNamespace(id=uuid4()))
    with pytest.raises(ValidationError):
        svc.create(ctx=_Ctx(), workspace_id=uuid4(), name="  ", params={})


def test_create_rejects_bad_visibility():
    svc = SavedSearchService()
    svc._set_tenant_context = MagicMock()
    svc._workspace = MagicMock(return_value=SimpleNamespace(id=uuid4()))
    with pytest.raises(ValidationError):
        svc.create(ctx=_Ctx(), workspace_id=uuid4(), name="S1", params={}, visibility="public")


def test_assert_mutable_allows_owner():
    row = SimpleNamespace(owner_id="u1")
    ctx = SimpleNamespace(user_id="u1", has_role=lambda r: False)
    SavedSearchService._assert_mutable(ctx, row)


def test_assert_mutable_rejects_other_non_admin():
    row = SimpleNamespace(owner_id="u1")
    ctx = SimpleNamespace(user_id="u2", has_role=lambda r: False)
    with pytest.raises(PermissionDeniedError):
        SavedSearchService._assert_mutable(ctx, row)
