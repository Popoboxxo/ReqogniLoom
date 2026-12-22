"""Reaction jobs (SPEC-reaction-rules 4.4/6.5). RLS policy ships in ``0172``.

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
        ("persistence", "0170_artifact_manual_overrides"),
    ]

    operations = [
        migrations.CreateModel(
            name="ReactionJob",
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
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("queued", "Queued"),
                            ("running", "Running"),
                            ("succeeded", "Succeeded"),
                            ("partial", "Partial"),
                            ("failed", "Failed"),
                            ("cancelled", "Cancelled"),
                        ],
                        default="queued",
                        max_length=16,
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[("linked", "Linked"), ("workspace", "Workspace")],
                        default="linked",
                        max_length=16,
                    ),
                ),
                ("workspace_id", models.UUIDField(blank=True, db_index=True, null=True)),
                ("item_type", models.CharField(blank=True, default="", max_length=64)),
                ("targets", models.JSONField(blank=True, default=list)),
                ("total", models.PositiveIntegerField(default=0)),
                ("changed", models.PositiveIntegerField(default=0)),
                ("skipped", models.PositiveIntegerField(default=0)),
                ("failed_count", models.PositiveIntegerField(default=0)),
                ("errors", models.JSONField(blank=True, default=list)),
                ("loop_detected", models.BooleanField(default=False)),
                (
                    "resume_cursor",
                    models.CharField(blank=True, default="", max_length=64),
                ),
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
                    "rule",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="reaction_jobs",
                        to="persistence.reactionrule",
                    ),
                ),
                (
                    "source_artifact",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="reaction_jobs",
                        to="persistence.artifact",
                    ),
                ),
                (
                    "triggered_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "pl_reaction_job",
                "ordering": ["-created_at"],
                "indexes": [
                    models.Index(
                        fields=["tenant", "status"], name="ix_reaction_job_status"
                    ),
                    models.Index(
                        fields=["tenant", "rule", "status"],
                        name="ix_reaction_job_rule_status",
                    ),
                ],
                "constraints": [
                    models.UniqueConstraint(
                        condition=models.Q(
                            ("rule__isnull", False),
                            ("source_artifact__isnull", False),
                            ("status", "queued"),
                        ),
                        fields=("tenant", "rule", "source_artifact"),
                        name="uq_reaction_job_queued",
                    )
                ],
            },
            managers=[
                ("objects", django.db.models.manager.Manager()),
                ("unscoped", django.db.models.manager.Manager()),
            ],
        ),
    ]
