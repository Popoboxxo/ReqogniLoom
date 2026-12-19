"""H-269 (#2518): dedupe ReviewPolicy tenant-global rows, enforce NULLS NOT DISTINCT.

``ReviewPolicy.Meta`` had ``UniqueConstraint(["tenant", "workspace_id"])`` without
``nulls_distinct=False``. PostgreSQL treats NULLs as distinct by default, so the
tenant-global row (``workspace_id IS NULL``) could exist more than once per
tenant. This migration first collapses existing duplicates (keeping the newest
row per tenant, tie-broken by ``id``) and only then re-creates the constraint
with ``NULLS NOT DISTINCT``.

Dedupe keeps the newest row by ``modified_at`` (``ReviewPolicy`` inherits
``AuditableModel``, which has ``created_at``/``modified_at`` -- there is no
``updated_at`` column). Foreign keys referencing a duplicate row are repointed
to the kept row before the duplicate is deleted, so no referenced row is lost.
"""
from django.db import migrations, models


def _dedupe_tenant_global_review_policies(apps, schema_editor):
    ReviewPolicy = apps.get_model("persistence", "ReviewPolicy")
    table = ReviewPolicy._meta.db_table
    pk_column = ReviewPolicy._meta.pk.column
    connection = schema_editor.connection
    quote = schema_editor.quote_name

    with connection.cursor() as cursor:
        # Newest row per tenant wins: modified_at DESC, id DESC as the
        # deterministic tie-break.
        cursor.execute(
            f"""
            SELECT tenant_id, kept_id, duplicate_id
            FROM (
                SELECT tenant_id,
                       first_value({quote(pk_column)}) OVER w AS kept_id,
                       {quote(pk_column)} AS duplicate_id,
                       row_number() OVER w AS rn
                FROM {quote(table)}
                WHERE workspace_id IS NULL
                WINDOW w AS (
                    PARTITION BY tenant_id
                    ORDER BY modified_at DESC, {quote(pk_column)} DESC
                )
            ) ranked
            WHERE rn > 1
            ORDER BY tenant_id, duplicate_id
            """
        )
        duplicates = cursor.fetchall()

        # Discover every foreign key that references ReviewPolicy's primary
        # key, so a referenced duplicate is repointed instead of deleted.
        cursor.execute(
            """
            SELECT con.conrelid::regclass::text AS child_table,
                   child_att.attname AS child_column
            FROM pg_constraint con
            JOIN generate_subscripts(con.conkey, 1) AS i ON true
            JOIN pg_attribute child_att
              ON child_att.attrelid = con.conrelid
             AND child_att.attnum = con.conkey[i]
            JOIN pg_attribute parent_att
              ON parent_att.attrelid = con.confrelid
             AND parent_att.attnum = con.confkey[i]
            WHERE con.contype = 'f'
              AND con.confrelid = %s::regclass
              AND parent_att.attname = %s
            """,
            [table, pk_column],
        )
        referencing_columns = cursor.fetchall()

        for _tenant_id, kept_id, duplicate_id in duplicates:
            for child_table, child_column in referencing_columns:
                cursor.execute(
                    f"UPDATE {child_table} SET {quote(child_column)} = %s "
                    f"WHERE {quote(child_column)} = %s",
                    [kept_id, duplicate_id],
                )
            cursor.execute(
                f"DELETE FROM {quote(table)} WHERE {quote(pk_column)} = %s",
                [duplicate_id],
            )


class Migration(migrations.Migration):

    dependencies = [
        ("persistence", "0164_quality_assessment_trigger_enum_values"),
    ]

    operations = [
        migrations.RunPython(
            _dedupe_tenant_global_review_policies,
            migrations.RunPython.noop,
        ),
        migrations.RemoveConstraint(
            model_name="reviewpolicy",
            name="uq_review_policy_scope",
        ),
        migrations.AddConstraint(
            model_name="reviewpolicy",
            constraint=models.UniqueConstraint(
                fields=("tenant", "workspace_id"),
                name="uq_review_policy_scope",
                nulls_distinct=False,
            ),
        ),
    ]
