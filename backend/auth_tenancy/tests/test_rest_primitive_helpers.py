"""Unit tests for the shared REST auth/workspace helpers (AUD-014)."""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from auth_tenancy.rest import (
    AuthContextMixin,
    get_auth_context_or_403,
    workspace_id_from_kwargs,
)
from persistence.errors import PermissionDeniedError, ValidationError


class TestGetAuthContextOr403:
    def test_returns_the_attached_context(self) -> None:
        ctx = object()
        request = SimpleNamespace(auth_context=ctx)
        assert get_auth_context_or_403(request) is ctx

    def test_missing_context_raises(self) -> None:
        with pytest.raises(PermissionDeniedError, match="Authentication required"):
            get_auth_context_or_403(SimpleNamespace())

    def test_mixin_exposes_the_same_contract(self) -> None:
        ctx = object()
        request = SimpleNamespace(auth_context=ctx)
        assert AuthContextMixin._auth_context(request) is ctx

    def test_mixin_raises_without_context(self) -> None:
        with pytest.raises(PermissionDeniedError):
            AuthContextMixin._auth_context(SimpleNamespace())


def _request_with_kwargs(kwargs: dict | None) -> SimpleNamespace:
    return SimpleNamespace(parser_context={"kwargs": kwargs} if kwargs is not None else None)


class TestWorkspaceIdFromKwargs:
    def test_parses_a_valid_workspace_id(self) -> None:
        workspace_id = uuid4()
        request = _request_with_kwargs({"workspace_id": str(workspace_id)})
        assert workspace_id_from_kwargs(request) == workspace_id

    def test_uuid_object_is_accepted(self) -> None:
        workspace_id = uuid4()
        request = _request_with_kwargs({"workspace_id": workspace_id})
        assert workspace_id_from_kwargs(request) == workspace_id

    def test_missing_workspace_id_raises(self) -> None:
        with pytest.raises(ValidationError, match="Missing workspace_id"):
            workspace_id_from_kwargs(_request_with_kwargs({}))

    def test_no_parser_context_raises(self) -> None:
        with pytest.raises(ValidationError, match="Missing workspace_id"):
            workspace_id_from_kwargs(_request_with_kwargs(None))

    def test_malformed_workspace_id_raises(self) -> None:
        request = _request_with_kwargs({"workspace_id": "not-a-uuid"})
        with pytest.raises(ValidationError, match="Invalid workspace_id"):
            workspace_id_from_kwargs(request)
