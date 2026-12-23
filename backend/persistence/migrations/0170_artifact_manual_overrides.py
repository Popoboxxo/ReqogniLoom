"""``Artifact.manual_overrides``: manually kept computed attributes."""

from __future__ import annotations

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("persistence", "0169_reaction_rules_rls"),
    ]

    operations = [
        migrations.AddField(
            model_name="artifact",
            name="manual_overrides",
            field=models.JSONField(
                blank=True,
                default=list,
                help_text=(
                    "Names of computed attributes whose value was set manually. "
                    "Reaction rules leave them alone until they are reset."
                ),
            ),
        ),
    ]
