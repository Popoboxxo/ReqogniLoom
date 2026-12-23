"""The 0173 reverse guard refuses to fabricate a severity assessment.

Reversing the ``AlterField`` would restore ``NOT NULL DEFAULT 'low'`` and
silently rewrite every NULL severity -- "nicht bewertet" (A-05) -- to ``low``.
The trailing ``RunPython`` guard runs first on reverse (Django unapplies
operations in reverse order) and refuses while any NULL row exists.

Structural and direct guard calls only: no ``MigrationExecutor`` reverse, so
the module stays cheap.
"""
from __future__ import annotations

import importlib
from types import SimpleNamespace

import pytest
from django.apps import apps as django_apps
from django.db import connection, migrations
from django.db.migrations.state import ProjectState

from persistence.models import Artifact, Risk, Tenant, Workspace
from persistence.tenancy import TenantContext

_MIGRATION = importlib.import_module(
    "persistence.migrations.0173_risk_severity_nullable"
)

pytestmark = pytest.mark.django_db


def _migration_apps():
    """The historical registry a migration sees (plain managers).

    The live registry's ``objects`` is the tenant-filtering manager and would
    require an armed tenant context; the real migration runs against historical
    models instead.
    """
    return ProjectState.from_apps(django_apps).apps


def _schema_editor() -> SimpleNamespace:
    return SimpleNamespace(connection=connection)


@pytest.fixture
def risk_factory(db):
    tenant = Tenant.objects.create(
        name="reverse-guard", slug="reverse-guard", is_active=True
    )
    TenantContext.set_tenant(tenant.id)
    workspace = Workspace.objects.create(tenant=tenant, name="reverse-guard-ws")

    def make(severity):
        artifact = Artifact.unscoped.create(
            tenant=tenant, workspace=workspace, artifact_type="Risk"
        )
        return Risk.unscoped.create(
            tenant=tenant,
            workspace_id=workspace.id,
            artifact=artifact,
            title="Risk",
            probability="high",
            impact="high",
            severity=severity,
            risk_score=9,
        )

    yield make
    TenantContext.clear_tenant()


def test_guard_is_the_last_operation_so_it_runs_first_on_reverse() -> None:
    operations = _MIGRATION.Migration.operations
    assert isinstance(operations[0], migrations.AlterField)
    assert operations[0].name == "severity"
    assert isinstance(operations[-1], migrations.RunPython)
    assert operations[-1].reverse_code is _MIGRATION.guard_reverse


def test_reverse_is_refused_while_a_null_severity_exists(risk_factory) -> None:
    risk_factory("high")  # a real assessment must not be counted ...
    risk_factory(None)  # ... only the unassessed row blocks

    with pytest.raises(RuntimeError) as excinfo:
        _MIGRATION.guard_reverse(_migration_apps(), _schema_editor())

    message = str(excinfo.value)
    assert "1 Risk row(s)" in message
    assert "WHERE severity IS NULL" in message

    # The guard arms app.current_tenant per tenant; a refusal must not leak it.
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('app.current_tenant', true)")
        assert cursor.fetchone()[0] in (None, "")


def test_reverse_counts_nulls_per_tenant(risk_factory) -> None:
    """A bypassing connection must not count every tenant's NULLs per tenant."""
    risk_factory(None)  # tenant A, armed by the fixture
    other = Tenant.objects.create(
        name="reverse-guard-b", slug="reverse-guard-b", is_active=True
    )
    workspace = Workspace.unscoped.create(tenant=other, name="reverse-guard-ws-b")
    artifact = Artifact.unscoped.create(
        tenant=other, workspace=workspace, artifact_type="Risk"
    )
    Risk.unscoped.create(
        tenant=other,
        workspace_id=workspace.id,
        artifact=artifact,
        title="Risk",
        probability="high",
        impact="high",
        severity=None,
        risk_score=9,
    )

    with pytest.raises(RuntimeError) as excinfo:
        _MIGRATION.guard_reverse(_migration_apps(), _schema_editor())

    # One NULL row in each of two tenants: without the per-tenant filter a
    # superuser connection (RLS bypassed) would count both rows in every
    # iteration and report 4.
    assert "2 Risk row(s)" in str(excinfo.value)


def test_reverse_passes_when_every_severity_is_assessed(risk_factory) -> None:
    risk_factory("high")

    assert (
        _MIGRATION.guard_reverse(_migration_apps(), _schema_editor()) is None
    )

    # A successful guard run must reset app.current_tenant as well.
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('app.current_tenant', true)")
        assert cursor.fetchone()[0] in (None, "")
