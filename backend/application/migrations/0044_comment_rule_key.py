"""``Comment.rule_key`` plus the index behind the duplicate-comment check."""

from __future__ import annotations

from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("application", "0043_domaineventoutbox_reclaim_count"),
    ]

    operations = [
        migrations.AddField(
            model_name="comment",
            name="rule_key",
            field=models.CharField(
                blank=True,
                help_text=(
                    "Key of the reaction rule that wrote the comment; "
                    "NULL for people."
                ),
                max_length=100,
                null=True,
            ),
        ),
        AddIndexConcurrently(
            model_name="comment",
            index=models.Index(
                fields=["artifact", "rule_key", "resolved"],
                name="idx_comment_artifact_rule",
            ),
        ),
    ]
