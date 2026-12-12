"""Unit tests for the nesting-safe tenant context manager (AUD-017)."""
from __future__ import annotations

import uuid

import pytest

from persistence.middleware import clear_request_tenant, tenant_scoped
from persistence.tenancy import TenantContext


@pytest.fixture
def clean_tenant(db):
    TenantContext.clear_tenant()
    yield
    TenantContext.clear_tenant()
    clear_request_tenant()


def test_arms_and_clears_when_nothing_was_set(clean_tenant) -> None:
    """Fresh-thread semantics: arm, then clear on exit (the old worker path)."""
    tenant_id = uuid.uuid4()
    with tenant_scoped(tenant_id):
        assert TenantContext.get_tenant() == tenant_id
    assert not TenantContext.is_set()


def test_restores_the_previous_context(clean_tenant) -> None:
    """Caller-thread semantics: the previous tenant is put back, not cleared."""
    outer = uuid.uuid4()
    inner = uuid.uuid4()
    TenantContext.set_tenant(outer)

    with tenant_scoped(inner):
        assert TenantContext.get_tenant() == inner

    assert TenantContext.get_tenant() == outer


def test_restores_on_exception(clean_tenant) -> None:
    outer = uuid.uuid4()
    TenantContext.set_tenant(outer)

    with pytest.raises(RuntimeError), tenant_scoped(uuid.uuid4()):
        raise RuntimeError("boom")

    assert TenantContext.get_tenant() == outer


def test_nested_scopes_restore_in_order(clean_tenant) -> None:
    first = uuid.uuid4()
    second = uuid.uuid4()
    with tenant_scoped(first):
        with tenant_scoped(second):
            assert TenantContext.get_tenant() == second
        assert TenantContext.get_tenant() == first
    assert not TenantContext.is_set()
