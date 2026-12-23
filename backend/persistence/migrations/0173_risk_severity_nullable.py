"""``Risk.severity`` becomes nullable: empty means "nicht bewertet" (A-05).

SPEC-reaction-rules 7.4 / AC-19. The value is computed by the tenant-wide
``risk_severity`` reaction rule (data migration ``0174``) which replaces the
former ``score_to_severity`` derivation and the ``editable="automation"`` write
lock. No default any more: a default would invent an assessment nobody made.

The index ``idx_risk_ws_severity`` is kept -- it still backs the
``query_risks_by_severity`` SeMetrics contract, and PostgreSQL indexes NULLs in
a b-tree index as well.
"""

from __future__ import annotations

from django.db import migrations, models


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
    ]
