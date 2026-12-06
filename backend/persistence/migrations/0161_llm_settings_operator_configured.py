# Issue #276 — mark the bootstrap-seeded LlmSettings row as non-authoritative.
#
# Context: ``llm_adapter.providers._apply_db_settings`` lets a stored row
# override the deployment's ``LLM_PROVIDER`` / ``LLM_MODEL`` configuration. The
# original migration 0026 seeded such a row itself, which pinned every fresh
# deployment to ``mock`` and made ``.env`` a silent no-op (issue #276). The seed
# was removed (0026 + 0056), but a first-run install then had no row at all and
# the bootstrap (``application.self_init``) needs one to stay usable.
#
# The seed is therefore back — guarded, and explicitly *not* authoritative:
#
#   * ``application.llm_settings_bootstrap.seed_default_llm_settings`` creates
#     the row only when (a) no row exists and (b) no LLM_* environment variable
#     is set, and it writes ``is_operator_configured=False``;
#   * ``_apply_db_settings`` gives such a row only what the environment leaves
#     empty, so a later ``LLM_PROVIDER`` change still takes effect without
#     touching the database.
#
# This migration is the schema half: a non-null boolean.
# ``AddField(default=True)`` backfills every existing row with ``True`` — i.e.
# every row a deployment already has keeps exactly the precedence it had before
# (it wins over the environment), which is what existing operators expect. The
# model default is also ``True``, so only the seed (which sets ``False``
# explicitly) can produce a non-authoritative row. No row is created, mutated
# beyond this new column's default, or deleted.
#
# ROLLBACK: ``python manage.py migrate persistence 0160_workspace_id_fk_constraints``
# drops the column. Losing it only means every remaining row behaves as it did
# before this migration (a row wins over the environment) — no row and no
# configuration is removed, so a rollback needs no data restore. Rolling forward
# again re-adds the column with ``True``; a bootstrap-seeded row then becomes
# authoritative until it is deleted or re-seeded, which is the pre-change
# behaviour and is reported as an environment override by the health check.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("persistence", "0160_workspace_id_fk_constraints"),
    ]

    operations = [
        migrations.AddField(
            model_name="llmsettings",
            name="is_operator_configured",
            field=models.BooleanField(
                default=True,
                help_text=(
                    "False only for the bootstrap-seeded default row (fresh "
                    "install without LLM_* environment configuration). Such a "
                    "row never overrides the environment; an admin save marks "
                    "it configured."
                ),
            ),
        ),
    ]
