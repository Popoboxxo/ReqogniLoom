"""Referential-integrity report for Artifact backing (spec §4.2).

Exits non-zero if any artifact-typed row lacks a backing Artifact or shares one
with another row::

    python manage.py check_artifact_backing

Must be run on a connection that can see every tenant's rows — see
:func:`_require_full_row_visibility`.
"""
from __future__ import annotations

import sys
from typing import Any

from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Count

from persistence.artifact_backing import ARTIFACT_TYPE_MODELS

#: Types with no ``workspace``/``workspace_id`` column of their own — they are
#: "artifact-first" models that reach their workspace *only* through the
#: mandatory Artifact FK, so there is no workspace-less row to skip.
_NO_OWN_WORKSPACE_COLUMN = {"StakeholderNeed", "ArchitectureElement", "TestCase"}

#: (app_label, model_name, workspace attribute) for every Artifact-backed type,
#: derived from the shared registry.
BACKED_TYPES: list[tuple[str, str, str | None]] = [
    (
        app_label,
        model_name,
        None if artifact_type in _NO_OWN_WORKSPACE_COLUMN else "workspace_id",
    )
    for artifact_type, (app_label, model_name) in sorted(ARTIFACT_TYPE_MODELS.items())
]


def _require_full_row_visibility() -> None:
    """Turn an RLS-blinded connection into a hard error, not a false ``OK``.

    ``.unscoped`` drops Django's tenant filter but not the Postgres policy.
    Every table below has ``FORCE ROW LEVEL SECURITY``, so running this command
    as the least-privilege app role (``docker compose exec backend ...``) with
    no ``app.current_tenant`` GUC armed would count **zero** rows everywhere
    and cheerfully report that all types are consistently backed.

    ``row_security = off`` makes Postgres raise instead of filtering, so the
    command either sees the whole database or fails visibly.
    """
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL row_security = off")


class Command(BaseCommand):
    help = "Report artifact-backing integrity for every artifact type."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--fix",
            action="store_true",
            help=(
                "Create the missing Artifact row for every backable unbacked row "
                "before reporting (#2454). Workspace-less rows stay skipped: "
                "Artifact.workspace is non-nullable, guessing would be worse."
            ),
        )

    @staticmethod
    def _backfill(model: Any, workspace_attr: str | None) -> int:
        """Give every backable unbacked row its Artifact; return the count.

        Same contract as ``0073_backfill_artifact_backing``: only rows with a
        known workspace are touched, and an existing Artifact is never replaced.
        Runs under ``row_security = off`` (armed by the caller), so the plain
        managers see every tenant's rows.
        """
        from persistence.models import Artifact

        artifact_type = next(
            key
            for key, value in ARTIFACT_TYPE_MODELS.items()
            if value == (model._meta.app_label, model._meta.object_name)
        )
        created = 0
        for row in model.unscoped.filter(artifact__isnull=True).iterator():
            workspace_id = (
                getattr(row, workspace_attr) if workspace_attr is not None else None
            )
            if workspace_id is None:
                continue
            artifact = Artifact.unscoped.create(
                artifact_type=artifact_type,
                tenant_id=row.tenant_id,
                workspace_id=workspace_id,
            )
            model.unscoped.filter(pk=row.pk).update(artifact=artifact)
            created += 1
        return created

    def handle(self, *args: Any, **options: Any) -> None:
        fix = bool(options.get("fix"))
        failures = 0
        # atomic() scopes the SET LOCAL to this command and nothing else.
        with transaction.atomic():
            _require_full_row_visibility()

            for app_label, model_name, workspace_attr in BACKED_TYPES:
                model = apps.get_model(app_label, model_name)
                if fix:
                    repaired = self._backfill(model, workspace_attr)
                    if repaired:
                        self.stdout.write(
                            f"FIXED {model_name}: {repaired} Artifact row(s) created."
                        )
                total = model.unscoped.count()
                unbacked = model.unscoped.filter(artifact__isnull=True)
                unbacked_total = unbacked.count()

                if workspace_attr is None:
                    backable, skipped = unbacked_total, 0
                else:
                    backable = unbacked.exclude(
                        **{f"{workspace_attr}__isnull": True}
                    ).count()
                    skipped = unbacked_total - backable

                duplicates = (
                    model.unscoped.exclude(artifact__isnull=True)
                    .values("artifact_id")
                    .annotate(n=Count("id"))
                    .filter(n__gt=1)
                    .count()
                )

                if backable or duplicates:
                    failures += 1
                    self.stdout.write(
                        f"FAIL {model_name}: {total} rows, {backable} backable but "
                        f"unbacked, {duplicates} shared Artifact rows, "
                        f"{skipped} skipped (no workspace)"
                    )
                else:
                    self.stdout.write(
                        f"OK   {model_name}: {total} rows, "
                        f"{skipped} skipped (no workspace)"
                    )

        if failures:
            self.stdout.write(f"{failures} type(s) failed the integrity check.")
            sys.exit(1)
        self.stdout.write("All artifact types are consistently backed.")
