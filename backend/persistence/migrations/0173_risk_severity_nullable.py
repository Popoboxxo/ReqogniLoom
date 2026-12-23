"""``Risk.severity`` becomes nullable: empty means "nicht bewertet" (A-05).

SPEC-reaction-rules 7.4 / AC-19. The value is computed by the tenant-wide
``risk_severity`` reaction rule (data migration ``0174``) which replaces the
former ``score_to_severity`` derivation and the ``editable="automation"`` write
lock. No default any more: a default would invent an assessment nobody made.

The index ``idx_risk_ws_severity`` is kept -- it still backs the
``query_risks_by_severity`` SeMetrics contract, and PostgreSQL indexes NULLs in
a b-tree index as well.

**Why the reverse is guarded.** The historical field was ``NOT NULL DEFAULT
'low'``. Reversing the ``AlterField`` would therefore rewrite every NULL to
``'low'`` *before* it re-applies ``SET NOT NULL`` -- turning every unassessed
risk into a fabricated ``low`` assessment that no human ever made (A-05). That
is silent data corruption: the rows survive, the meaning does not. The trailing
``RunPython`` guard runs first on reverse (Django unapplies operations in
reverse order) and refuses while any ``Risk.severity`` is NULL, naming the
count and the explicit remedy. With no NULL rows the reverse behaves as before.

``as_risk`` is under FORCE ROW LEVEL SECURITY keyed on ``app.current_tenant``
(``application/0009_risk_issue_rls_policies``), so the guard arms that GUC per
tenant exactly like ``0174_risk_severity_rule.seed``: without it an
unprivileged connection matches no rows and the guard could never refuse. A
superuser test connection bypasses RLS, so a passing test alone cannot prove
the loop is right -- hence it is explicit code, not an implicit assumption.
"""

from __future__ import annotations

from django.db import migrations, models


def _noop_forward(apps, schema_editor) -> None:
    """Nothing to do forward: the ``AlterField`` is the whole forward change."""


def _arm(schema_editor, tenant_id) -> None:
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SET app.current_tenant = %s", [str(tenant_id)])


def _disarm(schema_editor) -> None:
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("RESET app.current_tenant")


def guard_reverse(apps, schema_editor) -> None:
    """Refuse the reverse while unassessed risks would be falsified.

    Runs before the ``AlterField`` is unapplied (see the module docstring).
    A NULL severity means "nicht bewertet"; the historical column cannot hold
    that, so the operator has to decide consciously what the NULLs should
    become -- this guard never invents a value.

    ``as_risk`` is FORCE RLS, so the count is taken per tenant with
    ``app.current_tenant`` armed (the same pattern as ``0174``); the GUC is
    reset in a ``finally`` so a refused reverse leaks no tenant context. The
    per-tenant filter is explicit as well: under a permissive RLS setting (or a
    superuser connection) RLS would not narrow the rows, and without
    ``tenant_id=`` every iteration would count all tenants' NULLs once per
    tenant. The guard stays a hard refusal -- only the count becomes exact.
    """
    Risk = apps.get_model("persistence", "Risk")
    Tenant = apps.get_model("persistence", "Tenant")
    alias = schema_editor.connection.alias
    null_count = 0
    try:
        for tenant_id in Tenant.objects.using(alias).values_list("id", flat=True):
            _arm(schema_editor, tenant_id)
            null_count += (
                Risk.objects.using(alias)
                .filter(tenant_id=tenant_id, severity__isnull=True)
                .count()
            )
    finally:
        _disarm(schema_editor)
    if null_count:
        raise RuntimeError(
            f"Cannot reverse 0173_risk_severity_nullable: {null_count} Risk "
            "row(s) have severity NULL ('nicht bewertet', A-05). The historical "
            "field is NOT NULL with default 'low', so the reverse would silently "
            "turn every unassessed risk into a fabricated 'low' assessment. "
            "Decide consciously first: backfill the rows you mean to assess, "
            "e.g. UPDATE as_risk SET severity = '<low|medium|high>' "
            "WHERE severity IS NULL, or keep the migration applied. "
            "Then reverse again."
        )


class Migration(migrations.Migration):

    dependencies = [
        ("persistence", "0172_reaction_jobs_rls"),
    ]

    operations = [
        migrations.AlterField(
            model_name="risk",
            name="severity",
            field=models.CharField(
                blank=True,
                choices=[
                    ("low", "Low"),
                    ("medium", "Medium"),
                    ("high", "High"),
                ],
                help_text=(
                    "Computed by the 'risk_severity' reaction rule from "
                    "probability x impact; empty means 'not assessed'. A "
                    "manually set value is kept in the backing Artifact's "
                    "manual_overrides."
                ),
                max_length=16,
                null=True,
            ),
        ),
        # Last operation on purpose: Django unapplies operations in reverse
        # order, so this guard runs FIRST on reverse -- before the AlterField
        # could rewrite NULL -> 'low' (see the module docstring).
        migrations.RunPython(_noop_forward, guard_reverse),
    ]
