"""Tests for the ReviewPolicy persistence model (Phase 5, REQ-L2-RV-001).

``ReviewPolicy`` is a ``TenantScopedModel``, whose default manager requires an
active ``TenantContext`` (ARCH-L1-011) -- same convention as
``test_prompt_template_model.py`` and ``test_entity_schema.py``.
"""
from __future__ import annotations

import importlib
import uuid
from datetime import timedelta

import pytest
from django.apps import apps
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from persistence.models import ReviewPolicy, Tenant
from persistence.tests.conftest import active_tenant

migration = importlib.import_module(
    "persistence.migrations.0165_review_policy_nulls_not_distinct"
)

CONSTRAINT_SQL = (
    "ALTER TABLE pl_review_policy DROP CONSTRAINT uq_review_policy_scope"
)


class _Editor:
    """Minimal schema_editor stub: the migration only needs the connection."""

    def __init__(self) -> None:
        self.connection = connection

    @staticmethod
    def quote_name(name: str) -> str:
        return connection.ops.quote_name(name)


@pytest.mark.django_db
def test_review_policy_defaults_and_scope():
    tenant = Tenant.objects.create(name="t1", slug="t1")
    with active_tenant(tenant):
        row = ReviewPolicy.objects.create(
            tenant=tenant, workspace_id=None, mode="review_all", min_confidence=0.9
        )
    assert row.workspace_id is None
    assert row.mode == "review_all"
    assert row.min_confidence == 0.9


@pytest.mark.django_db
def test_second_tenant_global_row_is_rejected():
    """H-269 (#2518): NULLS NOT DISTINCT blocks a second tenant-global row."""
    tenant = Tenant.objects.create(name="t1", slug="t1")
    with active_tenant(tenant):
        ReviewPolicy.objects.create(tenant=tenant, workspace_id=None)
        with pytest.raises(IntegrityError), transaction.atomic():
            ReviewPolicy.objects.create(tenant=tenant, workspace_id=None)


@pytest.mark.django_db
def test_one_row_per_workspace_and_one_global_row_allowed():
    """The constraint still allows the global row plus one row per workspace."""
    tenant = Tenant.objects.create(name="t1", slug="t1")
    with active_tenant(tenant):
        ReviewPolicy.objects.create(tenant=tenant, workspace_id=None)
        ReviewPolicy.objects.create(tenant=tenant, workspace_id=uuid.uuid4())
        ReviewPolicy.objects.create(tenant=tenant, workspace_id=uuid.uuid4())
        assert ReviewPolicy.objects.filter(tenant=tenant).count() == 3

    other = Tenant.objects.create(name="t2", slug="t2")
    with active_tenant(other):
        # A tenant-global row per tenant is fine -- the constraint is scoped
        # by tenant.
        ReviewPolicy.objects.create(tenant=other, workspace_id=None)


@pytest.mark.django_db
def test_dedupe_keeps_newest_tenant_global_row():
    """The data step keeps the newest row (modified_at, tie-break id)."""
    tenant = Tenant.objects.create(name="t1", slug="t1")
    now = timezone.now()
    with active_tenant(tenant):
        # Simulate the pre-migration schema, under which duplicates were legal.
        with connection.cursor() as cursor:
            cursor.execute(CONSTRAINT_SQL)

        oldest = ReviewPolicy.objects.create(tenant=tenant, workspace_id=None)
        tie_a = ReviewPolicy.objects.create(tenant=tenant, workspace_id=None)
        tie_b = ReviewPolicy.objects.create(tenant=tenant, workspace_id=None)

        ReviewPolicy.objects.filter(pk=oldest.pk).update(
            modified_at=now - timedelta(hours=3)
        )
        ReviewPolicy.objects.filter(pk__in=[tie_a.pk, tie_b.pk]).update(
            modified_at=now - timedelta(hours=2)
        )

        migration._dedupe_tenant_global_review_policies(apps, _Editor())

        survivors = set(
            ReviewPolicy.objects.filter(tenant=tenant).values_list("pk", flat=True)
        )
        # newest wins; among equal timestamps the higher id wins.
        assert survivors == {max(tie_a.pk, tie_b.pk)}
