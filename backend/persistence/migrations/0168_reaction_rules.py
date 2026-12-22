"""Reaction rules (SPEC-reaction-rules 6.2). RLS policy ships in ``0169``.

Hand-written: ``makemigrations`` also picks up unrelated pending ``embedding``
alterations, which must not be smuggled into a feature migration.
"""

from __future__ import annotations

import uuid

import django.db.models.deletion
import django.db.models.manager
from django.conf import settings
from django.db import migrations, models


def _user_fk() -> models.ForeignKey:
    return models.ForeignKey(
        blank=True,
        null=True,
        on_delete=django.db.models.deletion.SET_NULL,
        related_name="+",
        to=settings.AUTH_USER_MODEL,
    )


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("persistence", "0167_prompt_git_source_rls_policy"),
    ]

    operations = [
        migrations.CreateModel(
            name="ReactionRule",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("modified_at", models.DateTimeField(auto_now=True)),
                ("version", models.IntegerField(default=1)),
                ("key", models.CharField(max_length=100)),
                ("name", models.CharField(max_length=200)),
                ("item_type", models.CharField(max_length=64)),
                ("active", models.BooleanField(default=True)),
                ("order", models.IntegerField(default=100)),
                ("trigger", models.JSONField(default=dict)),
                ("condition", models.TextField(blank=True, default="")),
                ("actions", models.JSONField(default=list)),
                ("matrices", models.JSONField(blank=True, default=dict)),
                ("error", models.TextField(blank=True, default="")),
                ("created_by", _user_fk()),
                ("modified_by", _user_fk()),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="%(class)s_set",
                        to="persistence.tenant",
                    ),
                ),
                (
                    "workspace",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="reaction_rules",
                        to="persistence.workspace",
                    ),
                ),
            ],
            options={
                "db_table": "pl_reaction_rule",
                "ordering": ["order", "key"],
                "indexes": [
                    models.Index(
                        fields=["tenant", "item_type", "workspace"],
                        name="ix_reaction_rule_type",
                    )
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("tenant", "workspace", "key"),
                        name="uq_reaction_rule_key",
                        nulls_distinct=False,
                    )
                ],
            },
            managers=[
                ("objects", django.db.models.manager.Manager()),
                ("unscoped", django.db.models.manager.Manager()),
            ],
        ),
    ]
