"""Realign every embedding column and its HNSW index to the configured width (#1018, #1019).

Why this exists
---------------
``persistence.embedding_dimensions.EMBEDDING_VECTOR_DIMENSIONS`` is the single
source of truth for the width of every ``VectorField`` in this project. It is
resolved from the environment at import time, so the *models* follow an
operator's ``EMBEDDING_VECTOR_DIMENSIONS=768`` immediately — but the *physical*
``vector(N)`` columns only change when DDL runs.

The workflow documented so far is ``makemigrations`` + ``migrate`` (see the
module docstring of ``persistence.embedding_dimensions``). That works for a
source checkout with a writable bind mount, but **not** for the shipped image
deployment: ``makemigrations`` writes the new migration file into the ephemeral
container filesystem, and the next ``docker compose up -d`` discards it. The
deployed columns therefore stay at whatever width the baked-in migration
history last wrote (hard ``384`` for the app tables, see migration 0069) while
the provider emits a different width — and every embedding write and semantic
search pass is skipped silently, because the write-side guard is best-effort by
design (that is the #1018/#1019 failure class).

This command is the persistent, image-compatible path. It reads the *actual*
pgvector column widths from the catalog and resizes each one — plus the HNSW
index that backs it — to
``persistence.embedding_dimensions.EMBEDDING_VECTOR_DIMENSIONS``. It needs no
writable filesystem, so it works unchanged inside the deployed image::

    python manage.py align_embedding_dimensions

Idempotency
-----------
A column that already has the target width is left untouched, so a second run
is a no-op. That is what makes it safe on every deploy.

Data preservation (#2211)
--------------------------
pgvector cannot cast between vector widths, so a plain ``ALTER COLUMN ...
TYPE`` would abort halfway. This command therefore does NOT rely on a cast:
for every affected column it reads the stored vectors first, resizes each one
in process (zero-pad when widening — cosine similarity is preserved exactly;
truncate when narrowing — the leading coordinates are kept), clears the column
with ``USING NULL::vector(N)`` and writes the resized vectors back inside the
same transaction before recreating the HNSW index. No non-NULL vector is
silently discarded any more; ``MemoryEntry`` (#2211) is included automatically
because the columns are discovered through the app registry.

A vector whose stored text cannot be parsed is the only case that cannot be
carried over. Those rows are re-embedded through the configured provider
after the resize (lazily imported, so this Layer-0 command keeps its import
graph) and the outcome is reported; if no provider is available the row is
left NULL and the output names `python manage.py backfill_embeddings` — the
same command that now also covers ``MemoryEntry``.

Dry run
-------
``--dry-run`` prints the same plan and non-NULL row counts, then exits before
the DDL block runs. It opens no transaction and changes nothing, so an operator
can review exactly which vectors a real run would discard. Without the flag the
behaviour is unchanged.

Required role (GitHub #1053)
----------------------------
Resizing a column and recreating its HNSW index is DDL, and Postgres reserves
DDL on those objects to their owner. The shipped ``docker-compose.yml`` gives
the ``backend`` / ``celery`` / ``migrate``-adjacent services the *least-
privilege* ``reqogniloom_app`` role (``DB_USER`` = ``DB_APP_USER``) while
``DB_USER`` / ``DB_PASSWORD`` is the cluster superuser the ``migrate`` service
connects with. So this command has two supported ways to obtain a role that owns
the tables and indexes, and the failure message names both:

1. ``docker compose run --rm migrate python manage.py
   align_embedding_dimensions`` — the ``migrate`` service is the one that already
   runs with owner credentials.
2. From a source checkout, with ``DB_USER`` / ``DB_PASSWORD`` pointing at the
   owner (``DB_APP_USER`` / ``DB_APP_PASSWORD`` stay the app role for the
   runtime services).

Neither is a new capability: the command has no owner-credential path of its
own, because the connection is resolved once in
``reqogniloom.settings.DATABASES`` from ``DB_USER`` / ``DB_PASSWORD``. What
changed in #1053 is only that the refusal is now an actionable
``CommandError`` instead of a raw ``ProgrammingError: must be owner of index
…``.

Layering (ADR-01): this lives in ``persistence`` (Layer 0), so it imports
neither ``llm_adapter`` nor ``application`` at module load. The target width
therefore comes from ``persistence.embedding_dimensions``, not from the
configured provider: matching the schema to the provider remains the operator's
job (set ``EMBEDDING_VECTOR_DIMENSIONS`` to the provider's output width first).
Columns and their indexes are discovered through the app registry and the
models' own index declarations, never a hardcoded list, so a model added later
is resized automatically.

The one runtime exception is the #2211 recovery hook: an unparseable stored
vector is re-embedded through the configured provider. That import is lazy
(inside :func:`_reembed_rows`) and degrades to "left NULL, run backfill" when
the layers above are unavailable, so the import graph this paragraph describes
is unchanged.
"""
from __future__ import annotations

import json
from typing import NamedTuple

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.utils import DatabaseError
from pgvector.django import HnswIndex

from persistence.embedding_dimensions import EMBEDDING_VECTOR_DIMENSIONS
from persistence.embedding_schema import EmbeddingColumn, column_type, embedding_columns

#: Substrings Postgres uses when the connected role lacks the rights a DDL
#: statement needs. ``must be owner of index <name>`` is what
#: ``DROP INDEX``/``CREATE INDEX`` raise for the least-privilege application
#: role; ``must be owner of table`` is the equivalent for the ``ALTER TABLE``.
#: Matched case-insensitively so a localized/uppercased server message still
#: hits (issue #1053).
_OWNERSHIP_ERROR_MARKERS = (
    "must be owner of",
    "permission denied for",
    "insufficientprivilege",
)


def _is_ownership_error(exc: BaseException) -> bool:
    """Whether *exc* is Postgres refusing a DDL statement over ownership/ACL.

    A dependency error raised inside the DDL block leaves the surrounding
    ``atomic()`` aborted, so every later statement in the same transaction
    reports ``current transaction is aborted`` too. Only the *first* message is
    therefore the diagnostic one; the markers are matched against the whole
    str() so a driver that prefixes the server text still hits.
    """
    text = str(exc).lower()
    return any(marker in text for marker in _OWNERSHIP_ERROR_MARKERS)


def _ownership_error_hint() -> str:
    """The operator-actionable half of the #1053 error message.

    Deliberately names *both* supported escape hatches instead of assuming
    which one an operator has: the compose ``migrate`` service (which connects
    as the cluster superuser ``DB_USER``) and an explicit owner-credential run
    from a source checkout.
    """
    return (
        "The connected database role owns neither the embedding table nor its "
        "HNSW index, so the resize DDL was refused. Two ways forward: (1) run "
        "it through the migration owner — `docker compose run --rm migrate "
        "python manage.py align_embedding_dimensions` (the `migrate` service "
        "connects as the superuser DB_USER/DB_PASSWORD, not the least-privilege "
        "app role); or (2) run it from a source checkout with owner credentials, "
        "setting DB_USER/DB_PASSWORD to the owner and DB_APP_USER/DB_APP_PASSWORD "
        "to the app role. The application role is deliberately not granted "
        "ownership of the tables or indexes."
    )


class _HnswSpec(NamedTuple):
    """Declarative HNSW index definition, read off the model (not the catalog).

    Rebuilding from the model's own declaration guarantees the recreated index
    matches what Django would have created, including ``opclasses`` (all four
    embedding indexes use ``vector_cosine_ops``) and the ``m`` /
    ``ef_construction`` tunables. Reading the catalog ``indexdef`` instead would
    re-create whatever an operator had manually changed — the opposite of
    aligning the database with the declared schema.
    """

    name: str
    m: int | None
    ef_construction: int | None
    opclass: str | None


def _hnsw_specs(column: EmbeddingColumn) -> list[_HnswSpec]:
    """Return the HNSW indexes declared on ``column``'s model, if any."""
    return [
        _HnswSpec(
            name=index.name,
            m=index.m,
            ef_construction=index.ef_construction,
            opclass=index.opclasses[0] if index.opclasses else None,
        )
        for index in column.model._meta.indexes
        if isinstance(index, HnswIndex) and column.field.name in index.fields
    ]


def _alter_column_sql(table: str, column: str, dimensions: int) -> str:
    """``ALTER TABLE`` that discards old-width vectors instead of aborting.

    ``USING NULL::vector(N)`` is the same deterministic discard migration 0069
    uses: Django's own ``AlterField`` DDL emits ``USING embedding::vector(N)``,
    which raises on any non-NULL row rather than clearing it.
    """
    quote = connection.ops.quote_name
    return (
        f"ALTER TABLE {quote(table)} ALTER COLUMN {quote(column)} "
        f"TYPE vector({dimensions}) USING NULL::vector({dimensions});"
    )


def _create_index_sql(table: str, column: str, spec: _HnswSpec) -> str:
    """Mirror the SQL Django's schema editor emits for a declared ``HnswIndex``."""
    quote = connection.ops.quote_name
    opclass = f" {spec.opclass}" if spec.opclass else ""
    with_params = []
    if spec.m is not None:
        with_params.append(f"m = {int(spec.m)}")
    if spec.ef_construction is not None:
        with_params.append(f"ef_construction = {int(spec.ef_construction)}")
    with_clause = f" WITH ({', '.join(with_params)})" if with_params else ""
    return (
        f"CREATE INDEX {quote(spec.name)} ON {quote(table)} "
        f"USING hnsw ({quote(column)}{opclass}){with_clause};"
    )


def _read_stored_vectors(column: EmbeddingColumn, cursor) -> list[tuple]:
    """Read ``(pk, embedding::text)`` for every non-NULL row of *column*.

    ``embedding::text`` is pgvector's own literal form (a JSON-shaped array),
    which is the only lossless way to survive the column type change without
    letting Postgres cast (it cannot cast between widths).
    """
    quote = connection.ops.quote_name
    pk_column = column.model._meta.pk.column
    cursor.execute(
        f"SELECT {quote(pk_column)}, {quote(column.column)}::text "
        f"FROM {quote(column.table)} "
        f"WHERE {quote(column.column)} IS NOT NULL"
    )
    return cursor.fetchall()


def _resize_vector_text(raw: str, dimensions: int) -> str:
    """Resize one pgvector literal to *dimensions* without dropping the row.

    Widening zero-pads: cosine similarity (and therefore every
    ``vector_cosine_ops`` HNSW order) is unchanged. Narrowing truncates to the
    leading coordinates — lossy, but the row keeps a usable, correctly sized
    vector instead of becoming NULL. Raises ``ValueError`` for unparseable
    input so the caller can fall back to a provider re-embed.
    """
    values = json.loads(raw)
    if not isinstance(values, list):
        raise ValueError("embedding literal is not an array")
    if len(values) >= dimensions:
        resized = values[:dimensions]
    else:
        resized = list(values) + [0.0] * (dimensions - len(values))
    return "[" + ",".join(repr(float(value)) for value in resized) + "]"


#: Rows written per ``UPDATE … WHERE pk`` round trip. Bounded so a very large
#: embedding table does not build one giant parameter list in memory.
_WRITEBACK_CHUNK = 500


def _write_back_vectors(
    column: EmbeddingColumn,
    cursor,
    pairs: list[tuple[object, str]],
) -> None:
    """Write the resized vectors back into ``column`` (after the ALTER)."""
    quote = connection.ops.quote_name
    pk_column = column.model._meta.pk.column
    sql = (
        f"UPDATE {quote(column.table)} SET {quote(column.column)} = %s::vector "
        f"WHERE {quote(pk_column)} = %s"
    )
    for start in range(0, len(pairs), _WRITEBACK_CHUNK):
        chunk = pairs[start : start + _WRITEBACK_CHUNK]
        cursor.executemany(sql, [(vector, pk) for pk, vector in chunk])


def _reembed_rows(column: EmbeddingColumn, ids: list[object]) -> tuple[int, int]:
    """Best-effort provider re-embed for rows whose vector could not be resized.

    Only reached when a stored vector literal could not be parsed (a corrupt
    row), so this is a rare recovery path. The imports are deliberately lazy:
    ``persistence`` is Layer 0 and must not import ``application``/
    ``llm_adapter`` at module load — the operator-facing command may use them at
    runtime, exactly like ``backfill_embeddings`` does.

    Returns:
        ``(embedded, failed)``; both zero when no key/provider is available.
    """
    if not ids:
        return 0, 0
    try:
        from application.embedding_backfill import embed_rows, model_key_for
    except Exception:  # noqa: BLE001 - recovery is optional, resizing is not
        return 0, len(ids)
    model_key = model_key_for(column.model)
    if model_key is None:
        return 0, len(ids)

    from collections import defaultdict

    from persistence.middleware import clear_request_tenant, set_request_tenant

    tenant_field = column.model._meta.get_field("tenant")
    rows = column.model._base_manager.filter(pk__in=ids).values_list(
        "pk", tenant_field.column
    )
    by_tenant: dict[object, list[object]] = defaultdict(list)
    for pk, tenant_id in rows:
        by_tenant[tenant_id].append(pk)

    totals = {"embedded": 0, "failed": 0}
    for tenant_id, pks in by_tenant.items():
        set_request_tenant(tenant_id)
        try:
            embed_rows(model_key, pks, totals=totals)
        finally:
            clear_request_tenant()
    return totals["embedded"], totals["failed"]


class Command(BaseCommand):
    help = (
        "Resize every embedding column (and its HNSW index) to "
        "EMBEDDING_VECTOR_DIMENSIONS, preserving stored vectors by resizing "
        "them in place (MemoryEntry included, #2211). Idempotent; unparseable "
        "vectors are re-embedded via the provider. Use --dry-run to report the "
        "plan and row counts without changing anything."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help=(
                "Print the planned column/index changes and the non-NULL row "
                "counts that a real run would resize, then exit without "
                "touching the schema (no DDL, no transaction opened)."
            ),
        )

    def handle(self, *args, **options) -> None:
        target = EMBEDDING_VECTOR_DIMENSIONS
        expected = f"vector({target})"
        # ``SET CONSTRAINTS`` is TRANSACTION-scoped, not savepoint-scoped, so
        # whether a restore is needed depends on whether this command owns the
        # surrounding transaction. Remember that before the DDL block below.
        restore_deferred = connection.in_atomic_block

        columns = embedding_columns()
        if not columns:
            self.stdout.write(
                self.style.WARNING(
                    "No VectorField found in the app registry; nothing to align."
                )
            )
            return

        already: list[EmbeddingColumn] = []
        pending: list[tuple[EmbeddingColumn, str]] = []
        missing: list[EmbeddingColumn] = []
        non_null_counts: list[tuple[str, int]] = []

        # Introspect before touching anything: the non-NULL counts must be
        # taken at the OLD width, and a missing column aborts the whole run
        # rather than resizing an inconsistent subset.
        with connection.cursor() as cursor:
            for column in columns:
                actual = column_type(cursor, column.table, column.column)
                if actual is None:
                    missing.append(column)
                    continue
                if actual == expected:
                    already.append(column)
                    continue
                cursor.execute(
                    f"SELECT count(*) FROM {connection.ops.quote_name(column.table)} "
                    f"WHERE {connection.ops.quote_name(column.column)} IS NOT NULL"
                )
                non_null_counts.append((column.label, cursor.fetchone()[0]))
                pending.append((column, actual))

        if missing:
            labels = ", ".join(f"{c.table}.{c.column}" for c in missing)
            raise CommandError(
                f"Embedding column(s) missing from the database: {labels}. "
                "Run `python manage.py migrate` first, then re-run this command."
            )

        if not pending:
            self.stdout.write(
                self.style.SUCCESS(
                    f"OK: all {len(already)} embedding column(s) are already "
                    f"{expected}; nothing to do (idempotent no-op)."
                )
            )
            return

        self.stdout.write(
            f"Aligning {len(pending)} embedding column(s) to {expected} "
            f"(persistence.embedding_dimensions.EMBEDDING_VECTOR_DIMENSIONS):"
        )
        for column, actual in pending:
            index_names = ", ".join(spec.name for spec in _hnsw_specs(column))
            detail = f"reindex {index_names}" if index_names else "no HNSW index declared"
            self.stdout.write(
                f"  - {column.label} ({column.table}.{column.column}): "
                f"{actual} -> {expected} ({detail})"
            )

        # #2211: vectors are resized, not discarded. Report what will be
        # carried over so an operator can see the scale of the in-place rewrite.
        affected = [(label, count) for label, count in non_null_counts if count]
        if affected:
            self.stdout.write(
                "Existing vectors will be resized in place (zero-padded when "
                "widening, truncated when narrowing) instead of discarded "
                "(#2211):"
            )
            for label, count in affected:
                self.stdout.write(f"  - {label}: {count} row(s)")
            self.stdout.write(
                "A vector whose literal cannot be parsed is re-embedded through "
                "the configured provider; `python manage.py backfill_embeddings` "
                "remains the path for rows left NULL (it covers MemoryEntry too)."
            )
        else:
            self.stdout.write(
                "No existing vectors in the affected column(s) (all NULL); "
                "nothing is discarded."
            )

        if options.get("dry_run"):
            self.stdout.write(
                self.style.WARNING(
                    f"--dry-run: no changes made. Re-run without --dry-run to "
                    f"resize {len(pending)} column(s) to {expected}."
                )
            )
            return

        reindexed = 0
        preserved = 0
        unparseable: list[tuple[EmbeddingColumn, list[object]]] = []
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                # Django creates every FK as DEFERRABLE INITIALLY DEFERRED, so a
                # row written earlier in this transaction leaves pending FK
                # trigger events on the table, and Postgres then refuses the
                # ALTER below with "cannot ALTER TABLE ... because it has
                # pending trigger events" (the same rule
                # memory/0005_backfill_memory_entry.py works around). Flushing
                # them first is a no-op when nothing is pending and turns a
                # latent FK violation into an immediate, loud failure. Own
                # transaction in normal use, so this only matters when the
                # command runs inside a larger transaction with prior writes.
                cursor.execute("SET CONSTRAINTS ALL IMMEDIATE;")
                for column, _actual in pending:
                    specs = _hnsw_specs(column)
                    stored = _read_stored_vectors(column, cursor)
                    resized: list[tuple[object, str]] = []
                    failed_ids: list[object] = []
                    for pk, raw in stored:
                        try:
                            resized.append((pk, _resize_vector_text(raw, target)))
                        except (TypeError, ValueError):
                            # Corrupt literal: leave it to the provider
                            # re-embed after the transaction commits.
                            failed_ids.append(pk)
                    # DROP before the type change, CREATE after: ``ALTER COLUMN
                    # ... TYPE`` on an indexed vector column would otherwise try
                    # to rebuild HNSW against the old opclass shape (migration
                    # 0069 dropped/recreated for the same reason).
                    for spec in specs:
                        cursor.execute(
                            f"DROP INDEX IF EXISTS {connection.ops.quote_name(spec.name)};"
                        )
                    cursor.execute(
                        _alter_column_sql(column.table, column.column, target)
                    )
                    if resized:
                        _write_back_vectors(column, cursor, resized)
                        preserved += len(resized)
                    for spec in specs:
                        cursor.execute(_create_index_sql(column.table, column.column, spec))
                        reindexed += 1
                    if failed_ids:
                        unparseable.append((column, failed_ids))
        except DatabaseError as exc:
            # GitHub #1053. Resizing a column and its HNSW index is DDL, and
            # DDL is owner-only in Postgres. Run as the least-privilege app
            # role (the documented `docker-compose.yml` default, DB_USER =
            # DB_APP_USER) this dies with the raw
            #   django.db.utils.ProgrammingError: must be owner of index
            #   mem_entry_embedding_hnsw
            # which tells an operator nothing actionable — the fix lives in
            # which *role* they ran it as, not in anything they typed.
            #
            # ``DatabaseError`` rather than ``ProgrammingError`` because the
            # exact subclass depends on the psycopg version mapping of
            # SQLSTATE 42501 (``InsufficientPrivilege``); the message marker in
            # :func:`_is_ownership_error` is what actually decides, and every
            # non-ownership database error is re-raised untouched so a genuine
            # SQL bug is not laundered into "check your credentials".
            if _is_ownership_error(exc):
                raise CommandError(
                    "Could not resize the embedding column(s): the connected "
                    "database role is not the owner of the table or its HNSW "
                    f"index. Database said: {exc}\n\n"
                    + _ownership_error_hint()
                ) from exc
            raise
        finally:
            # ``SET CONSTRAINTS ALL IMMEDIATE`` is TRANSACTION-scoped, not
            # savepoint-scoped: the ``transaction.atomic()`` above is only a
            # savepoint when this command runs inside an outer transaction
            # (e.g. under pytest's per-test transaction), and there the
            # IMMEDIATE mode outlives it. Restore DEFERRED — Django's default
            # for the FK constraints it creates — so the outer transaction is
            # not left checking every constraint eagerly. Best-effort: a failed
            # DDL leaves the transaction aborted, where the restore itself
            # errors, and that must not mask the DDL outcome.
            if restore_deferred:
                try:
                    with connection.cursor() as cursor:
                        cursor.execute("SET CONSTRAINTS ALL DEFERRED;")
                except Exception as exc:  # noqa: BLE001 - never mask the DDL outcome
                    self.stderr.write(
                        self.style.WARNING(
                            f"Could not restore deferred constraints: {exc}"
                        )
                    )

        self.stdout.write(
            self.style.SUCCESS(
                f"OK: resized {len(pending)} embedding column(s) to {expected}, "
                f"preserved {preserved} vector(s) and reindexed {reindexed} HNSW "
                f"index/indices. "
                + (
                    f"{len(already)} column(s) were already {expected}."
                    if already
                    else ""
                )
            )
        )

        if unparseable:
            reembedded = 0
            failed = 0
            for column, row_ids in unparseable:
                column_reembedded, column_failed = _reembed_rows(column, row_ids)
                reembedded += column_reembedded
                failed += column_failed
                self.stdout.write(
                    f"  {column.label}: {len(row_ids)} unparseable vector(s) — "
                    f"re-embedded {column_reembedded}, left NULL {column_failed}."
                )
            if failed:
                self.stdout.write(
                    self.style.WARNING(
                        f"{failed} vector(s) could not be re-embedded and stay "
                        "NULL. Run `python manage.py backfill_embeddings --force` "
                        "once the embedding provider is reachable."
                    )
                )
            else:
                self.stdout.write(
                    self.style.SUCCESS(
                        f"Re-embedded {reembedded} vector(s) whose stored literal "
                        "could not be resized."
                    )
                )
