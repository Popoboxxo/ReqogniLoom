"""F1 — delete ``we_*`` rows whose ``workspace_id`` no longer resolves.

Why this module exists
----------------------
``workflow/0021_we_item_state_integrity`` adds
``fk_we_state_workspace`` to ``we_item_state`` **without** ``NOT VALID``, so
PostgreSQL validates every existing row at ``ADD CONSTRAINT`` time. The POC
database carried 2739 ``we_item_state`` rows plus 42 ``we_engine_definition``
rows whose parent ``pl_workspace`` row is gone (historical bulk import /
load-test backfill, measured 2026-10-02/03 — see 0021's data preflight
docstring). Those rows raised ``ForeignKeyViolation``, the migration
transaction rolled back completely and ``migrate`` was deadlocked with no
``django_migrations`` entry.

Operator decision 2026-10-08: the orphans are unreachable legacy and **may be
deleted**; future truncation goes through the new FK/CASCADE.

Why a module and not just the command
-------------------------------------
The identical delete logic is needed in two places that must never drift apart:

* ``workflow.management.commands.cleanup_workflow_orphans`` — the operator-facing
  command the deploy stack runs **before** ``migrate`` (a cleanup migration
  depending on 0021 could never run on a database where 0021 still fails, and a
  second leaf node depending on 0020 trips ``MultipleLeafNodesError``).
* ``workflow/0022_we_engine_definition_workspace_fk`` — the in-migration
  ``RunPython`` pre-step that keeps a plain ``manage.py migrate`` from failing
  on the definition orphans.

The module is deliberately free of any model import: migrations must not depend
on the live model classes, and raw SQL is what both callers need anyway
(``we_item_state`` and ``we_engine_definition`` carry ``FORCE ROW LEVEL SECURITY``
since ``workflow/0015``, which applies to the table owner too).

Ordering is load-bearing
------------------------
``we_item_state`` is deleted first: every orphan item state observed on the POC
stack referenced an orphan definition, so clearing the states first is what
makes the definition delete legal (``WorkflowItemState.definition`` is
``on_delete=PROTECT``). A definition that is still referenced by a *valid*
item state makes the second ``DELETE`` fail loudly at the database instead of
silently deleting reachable data — fail-closed by design.

Idempotency
----------
Both statements are ``DELETE ... WHERE NOT EXISTS ...``, so re-running is a
no-op that reports 0 rows. On a fresh database the tables do not exist yet;
:func:`delete_workspace_orphans` and :func:`count_workspace_orphans`
introspect ``information_schema`` first, so the first run is a no-op as well.

Reversibility
-------------
The deleted rows **cannot** be restored — there is no copy and no log of them,
and the operator decision explicitly accepted the loss (they were unreachable
legacy data). The reverse of every data step is therefore a documented no-op.
"""

from __future__ import annotations

from typing import Any

#: Parent table both orphans point at.
WORKSPACE_TABLE = "pl_workspace"

#: ``workflow.models.WorkflowItemState`` (``we_item_state``).
ITEM_STATE_TABLE = "we_item_state"

#: ``workflow.models.WorkflowEngineDefinition`` (``we_engine_definition``).
ENGINE_DEFINITION_TABLE = "we_engine_definition"

#: Deletion order — see the module docstring, "Ordering is load-bearing".
TABLES_IN_DELETE_ORDER: tuple[str, ...] = (ITEM_STATE_TABLE, ENGINE_DEFINITION_TABLE)

#: Type-definition tables that gained a workspace FK in Plan G G1.4 (#1403).
#: Unlike the ``we_*`` tables their orphans are *archived* before deletion, so
#: a reverse migration can restore them (ENT-G2 = A+, QR-S16).
DEFINITION_TABLES: tuple[str, ...] = (
    "lt_workspace_definition",
    "ad_workspace_definition",
)


def archive_table_name(table: str) -> str:
    """Return the archive table paired with *table* (``<table>_orphan_archive``)."""
    return f"{table}_orphan_archive"


def current_role_can_bypass_rls(connection: Any) -> bool:
    """True when ``current_user`` has ``BYPASSRLS`` or is a superuser.

    The single implementation of the capability probe: the operator command and
    the G1.4 migrations both need it before they touch a ``FORCE ROW LEVEL
    SECURITY`` table (see :func:`require_rls_bypass`).
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT rolbypassrls OR rolsuper FROM pg_roles WHERE rolname = current_user"
        )
        row = cursor.fetchone()
    return bool(row and row[0])


def require_rls_bypass(connection: Any, operation: str) -> None:
    """Abort with a diagnosable message unless the role can see past RLS.

    Without ``BYPASSRLS``/superuser a ``SET LOCAL row_security = off`` + query on
    a ``FORCE ROW LEVEL SECURITY`` table fails with a bare
    ``insufficient_privilege`` — mid-deploy and without naming the cause. This
    turns that into an actionable error. It never turns a passing run into a
    failing one: such a role already fails at the first affected statement.
    """
    if current_role_can_bypass_rls(connection):
        return
    raise RuntimeError(
        f"{operation} requires a role with BYPASSRLS or superuser rights "
        "(the migrate service). Under an RLS-bound role the rows are either "
        "invisible (a silent zero-row report) or the write raises "
        "insufficient_privilege."
    )


def _table_exists(cursor: Any, table: str) -> bool:
    """True when *table* is visible in the connection's current schema.

    Checked before acting so a fresh database (pre-``CreateModel``) is a
    no-op instead of a ``UndefinedTable`` abort.
    """
    cursor.execute(
        "SELECT 1 FROM information_schema.tables "
        "WHERE table_schema = current_schema() AND table_name = %s",
        [table],
    )
    return cursor.fetchone() is not None


def _orphan_predicate() -> str:
    """The ``workspace_id`` has no parent row — shared by count and delete.

    ``SET LOCAL row_security = off`` (issued once per transaction by the
    functions below) is what makes these statements see the rows under
    ``FORCE ROW LEVEL SECURITY`` — the same house pattern as
    ``workflow/0018_restore_states_hijacked_by_outdate.py``.
    """
    return (
        "NOT EXISTS ("
        f'SELECT 1 FROM "{WORKSPACE_TABLE}" AS w WHERE w.id = orphan.workspace_id'
        ")"
    )


def _assert_atomic(connection: Any) -> None:
    if not connection.in_atomic_block:
        raise RuntimeError(
            "workspace orphan cleanup must run inside transaction.atomic(); "
            "SET LOCAL row_security = off is scoped to a transaction"
        )


def count_workspace_orphans(
    connection: Any, tables: tuple[str, ...] = TABLES_IN_DELETE_ORDER
) -> dict[str, int]:
    """Count the orphans :func:`delete_workspace_orphans` would remove.

    Read-only counterpart for the command's ``--dry-run`` and for operators
    who want the number before deciding. Same transaction/RLS scoping rules as
    :func:`delete_workspace_orphans`.
    """
    _assert_atomic(connection)
    counts: dict[str, int] = {table: 0 for table in tables}

    with connection.cursor() as cursor:
        if not _table_exists(cursor, WORKSPACE_TABLE):
            return counts

        cursor.execute("SET LOCAL row_security = off")
        for table in tables:
            if not _table_exists(cursor, table):
                continue
            cursor.execute(
                f'SELECT count(*) FROM "{table}" AS orphan '
                f"WHERE {_orphan_predicate()}"
            )
            counts[table] = cursor.fetchone()[0]

    return counts


def delete_workspace_orphans(
    connection: Any, tables: tuple[str, ...] = TABLES_IN_DELETE_ORDER
) -> dict[str, int]:
    """Delete workspace orphans from *tables*; return per-table counts.

    Runs in the caller's transaction — the caller is responsible for wrapping
    this in ``transaction.atomic()`` (the management command) or for relying on
    the migration's own atomic block (``RunPython``), because the
    ``SET LOCAL row_security = off`` below is only scoped to such a transaction.

    Returns a mapping ``{table_name: deleted_row_count}``; missing tables yield
    ``0`` rather than an error.
    """
    _assert_atomic(connection)
    deleted: dict[str, int] = {table: 0 for table in tables}

    with connection.cursor() as cursor:
        if not _table_exists(cursor, WORKSPACE_TABLE):
            # Pre-``CreateModel`` database: nothing to clean, nothing to report.
            return deleted

        # FORCE RLS applies to the table owner (workflow/0015), so without this
        # both DELETEs would silently match zero rows.
        cursor.execute("SET LOCAL row_security = off")

        for table in tables:
            if not _table_exists(cursor, table):
                continue
            cursor.execute(
                f'DELETE FROM "{table}" AS orphan WHERE {_orphan_predicate()}'
            )
            deleted[table] = cursor.rowcount

    return deleted


def archive_and_delete_workspace_orphans(
    connection: Any, tables: tuple[str, ...] = DEFINITION_TABLES
) -> dict[str, int]:
    """Copy orphans into ``<table>_orphan_archive``, then delete them.

    ENT-G2 = A+ (QR-S16): deletion is reversible. The copy and the delete are
    one statement per table (``WITH moved AS (DELETE … RETURNING *) INSERT INTO
    archive SELECT …``), so a failure can never leave an archived-but-not-deleted
    or deleted-but-not-archived row behind.

    The archive tables are created by the G1.4 migrations; a missing archive is
    treated as a programming error on the caller's side and skipped here only
    for tables that do not exist at all (fresh database). Runs in the caller's
    transaction (``SET LOCAL row_security = off``).
    """
    _assert_atomic(connection)
    archived: dict[str, int] = {table: 0 for table in tables}

    with connection.cursor() as cursor:
        if not _table_exists(cursor, WORKSPACE_TABLE):
            return archived

        cursor.execute("SET LOCAL row_security = off")
        for table in tables:
            archive = archive_table_name(table)
            if not _table_exists(cursor, table) or not _table_exists(cursor, archive):
                continue
            cursor.execute(
                f'WITH moved AS (DELETE FROM "{table}" AS orphan '
                f"WHERE {_orphan_predicate()} RETURNING *) "
                f'INSERT INTO "{archive}" SELECT moved.*, now() FROM moved'
            )
            archived[table] = cursor.rowcount

    return archived


def restore_archived_orphans(
    connection: Any, tables: tuple[str, ...] = DEFINITION_TABLES
) -> dict[str, int]:
    """Copy archived orphans back into their source table and empty the archive.

    The reverse of :func:`archive_and_delete_workspace_orphans`. Called by the
    reverse ``RunPython`` of the G1.4 migrations *after* the FK has been dropped
    again (Django reverses operations in order), so the workspace-less rows can
    be re-inserted.
    """
    _assert_atomic(connection)
    restored: dict[str, int] = {table: 0 for table in tables}

    with connection.cursor() as cursor:
        if not _table_exists(cursor, WORKSPACE_TABLE):
            return restored

        cursor.execute("SET LOCAL row_security = off")
        for table in tables:
            archive = archive_table_name(table)
            if not _table_exists(cursor, table) or not _table_exists(cursor, archive):
                continue

            # The archive carries the source columns in their original order
            # plus ``archived_at``; an explicit list keeps that trailing column
            # out of the INSERT.
            cursor.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = %s "
                "ORDER BY ordinal_position",
                [table],
            )
            columns = [row[0] for row in cursor.fetchall()]
            column_list = ", ".join(f'"{column}"' for column in columns)
            cursor.execute(
                f'INSERT INTO "{table}" ({column_list}) '
                f'SELECT {column_list} FROM "{archive}"'
            )
            restored[table] = cursor.rowcount
            cursor.execute(f'DELETE FROM "{archive}"')

    return restored

