"""D-10 — raw ``workspace_id`` foreign keys on the seven plain-UUID entities.

Decision D-10 (user-confirmed 2026-12-04): ``Adr``, ``Risk``, ``Goal``,
``MainGoal``, ``Issue``, ``ChangeRequest`` and ``ChangeImpactRun`` each carry a
plain ``workspace_id`` ``UUIDField`` with **no** referential integrity, so a row
can point at a workspace that does not exist. This migration adds a real
``FOREIGN KEY (workspace_id) REFERENCES pl_workspace(id)`` constraint at the
database level.

The model fields stay untouched (``models.UUIDField(db_index=True)``), so
``makemigrations --check`` reports no drift. ``RunSQL`` is used deliberately:
a ``Meta.constraints`` / ``ForeignKey`` declaration would change the model state
(and thus the column type / generated migration), which D-10 explicitly rules
out.

Staged per table
----------------
1. **Pre-check** (read-only): a ``DO`` block counts rows whose ``workspace_id``
   has no matching ``pl_workspace`` row and raises ``EXCEPTION`` naming the table
   and the count. Nothing is deleted or rewritten — on a dirty database the
   operator chooses the cleanup. This fails *loudly* instead of silently losing
   tenant data.
2. **Add** the constraint ``NOT VALID`` — keeps the ``ACCESS EXCLUSIVE`` lock
   short on a large table (no full scan under the lock).
3. **Validate** the constraint — the full-table scan runs under a weaker lock.

Deletion semantics: no ``ON DELETE`` clause is emitted, i.e. PostgreSQL's
default ``NO ACTION``. Hard-deleting a workspace that still owns rows is refused;
workspaces are soft-closed (``is_active=False``) in normal operation, so this is
the intended guard.

Reverse: ``DROP CONSTRAINT IF EXISTS`` for every table; the column and its index
are never touched, so ``up -> down -> up`` is deterministic and lossless.
"""

from __future__ import annotations

from django.db import migrations

#: ``(table, column)`` pairs, in model-definition order. ``pl_workspace`` is the
#: parent for every one of them.
_TABLES = (
    "as_adr",
    "as_risk",
    "as_goal",
    "as_main_goal",
    "as_issue",
    "as_change_request",
    "as_change_impact_run",
)

_PARENT_TABLE = "pl_workspace"


def _constraint_name(table: str) -> str:
    return f"fk_{table}_workspace_id"


def _precheck_sql() -> str:
    """One ``DO`` block per table; aborts before any constraint is added."""
    blocks = []
    for table in _TABLES:
        blocks.append(
            f"""
DO $$
DECLARE
    orphan_count bigint;
BEGIN
    SELECT count(*) INTO orphan_count
      FROM {table} t
     WHERE NOT EXISTS (
         SELECT 1 FROM {_PARENT_TABLE} w WHERE w.id = t.workspace_id
     );
    IF orphan_count > 0 THEN
        RAISE EXCEPTION
            '{table}: % row(s) reference a non-existent workspace_id; '
            'resolve the orphans before adding {_constraint_name(table)}',
            orphan_count;
    END IF;
END
$$;"""
        )
    return "\n".join(blocks)


def _add_sql() -> str:
    return "\n".join(
        f"ALTER TABLE {table} ADD CONSTRAINT {_constraint_name(table)} "
        f"FOREIGN KEY (workspace_id) REFERENCES {_PARENT_TABLE}(id) NOT VALID;"
        for table in _TABLES
    )


def _validate_sql() -> str:
    return "\n".join(
        f"ALTER TABLE {table} VALIDATE CONSTRAINT {_constraint_name(table)};"
        for table in _TABLES
    )


def _drop_sql() -> str:
    return "\n".join(
        f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {_constraint_name(table)};"
        for table in _TABLES
    )


class Migration(migrations.Migration):

    dependencies = [
        # ChangeImpactRun is created in 0158, so this must run after it.
        ("persistence", "0159_audit_2026_12_04_indexes"),
    ]

    operations = [
        # 1. Loud, read-only pre-flight: never deletes tenant data.
        migrations.RunSQL(
            sql=_precheck_sql(),
            reverse_sql=migrations.RunSQL.noop,
        ),
        # 2. Add NOT VALID (short lock), 3. validate (weak lock). The reverse of
        #    the ADD operation drops every constraint; VALIDATE is a no-op then.
        migrations.RunSQL(sql=_add_sql(), reverse_sql=_drop_sql()),
        migrations.RunSQL(
            sql=_validate_sql(),
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
