"""Tier ladder service: the tenant boundary on the write path (H-59)."""
from __future__ import annotations

import pytest

from application.base import NotFoundError
from application.tier_ladder_service import TierLadderService
from persistence.models import WorkspaceTier
from persistence.tests.factories import (
    active_tenant,
    ctx_for_user,
    make_user,
    make_workspace,
)

pytestmark = pytest.mark.django_db


def test_replace_refuses_a_workspace_of_another_tenant() -> None:
    """H-59: an admin of tenant B must not rewrite tenant A's ladder."""
    with active_tenant() as tenant_a:
        foreign = make_workspace(tenant_a)
    with active_tenant() as tenant_b:
        admin = make_user(tenant_b)
        ctx = ctx_for_user(tenant_b, admin, roles=("admin",))

        with pytest.raises(NotFoundError):
            TierLadderService().replace(
                foreign.id,
                [{"tier_key": "only", "rule": "first", "from_end": 0}],
                ctx,
            )

        # Nothing was written into the foreign workspace.
        assert not WorkspaceTier.unscoped.filter(workspace_id=foreign.id).exists()
