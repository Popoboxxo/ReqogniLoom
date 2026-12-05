"""Tests for ``manage.py align_embedding_dimensions`` (#1018, #1019).

The command is the persistent, image-deployment counterpart to the
``makemigrations`` + ``migrate`` path: it resizes the *physical* pgvector
columns (and their HNSW indexes) to
``persistence.embedding_dimensions.EMBEDDING_VECTOR_DIMENSIONS`` directly, so
nothing has to be written to the container filesystem.

The schema DDL runs inside the test transaction (PostgreSQL DDL is
transactional), so every change here is rolled back when the test ends — the
suite's 384 default is restored for the next test.
"""
from __future__ import annotations

from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from persistence.embedding_schema import column_type, embedding_columns

#: Empirically confirmed against the migrated schema: four models carry a
#: ``VectorField`` (the plan's "five" counted the retired ``IcdVersion``, which
#: Task 28c-2 dropped). Discovery must find exactly these — a missing one means
#: an embedding column would silently stay at the wrong width.
_EXPECTED_LABELS = {
    "Requirement.embedding",
    "TraceLink.embedding",
    "Icd.embedding",
    "MemoryEntry.embedding",
}

#: The HNSW index that backs each column above.
_EXPECTED_INDEXES = {
    "pl_req_embedding_hnsw",
    "pl_tracelink_embedding_hnsw",
    "icd_embedding_hnsw",
    "mem_entry_embedding_hnsw",
}


def _run() -> str:
    out = StringIO()
    call_command("align_embedding_dimensions", stdout=out, stderr=out)
    return out.getvalue()


def _column_types() -> dict[str, str]:
    with connection.cursor() as cursor:
        return {
            column.label: column_type(cursor, column.table, column.column)
            for column in embedding_columns()
        }


def _hnsw_index_defs() -> dict[str, str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT indexname, indexdef FROM pg_indexes "
            "WHERE indexname = ANY(%s)",
            [sorted(_EXPECTED_INDEXES)],
        )
        return dict(cursor.fetchall())


@pytest.mark.django_db
class TestAlignEmbeddingDimensions:
    def test_registry_discovers_every_embedding_column(self) -> None:
        assert {column.label for column in embedding_columns()} == _EXPECTED_LABELS

    def test_default_run_is_a_no_op_when_columns_already_match(self) -> None:
        """The shipped default target (384) matches the migrated schema, so the
        command must change nothing and say so — that is the idempotency
        guarantee a deploy relies on."""
        output = _run()

        assert "idempotent no-op" in output
        assert set(_column_types().values()) == {"vector(384)"}

    def test_resizes_every_column_and_reindexes_every_hnsw_index(
        self, monkeypatch
    ) -> None:
        import persistence.management.commands.align_embedding_dimensions as cmd

        monkeypatch.setattr(cmd, "EMBEDDING_VECTOR_DIMENSIONS", 768)

        output = _run()

        assert set(_column_types().values()) == {"vector(768)"}
        assert "reindexed 4 HNSW index/indices" in output

        index_defs = _hnsw_index_defs()
        assert set(index_defs) == _EXPECTED_INDEXES
        for definition in index_defs.values():
            assert "hnsw" in definition.lower()
            assert "vector_cosine_ops" in definition

    def test_reports_nothing_discarded_when_no_vectors_are_stored(
        self, monkeypatch
    ) -> None:
        """The all-NULL branch must say so explicitly instead of warning about a
        data loss that cannot happen (fresh deployment / freshly backfilled)."""
        import persistence.management.commands.align_embedding_dimensions as cmd

        monkeypatch.setattr(cmd, "EMBEDDING_VECTOR_DIMENSIONS", 768)

        output = _run()

        assert "nothing is discarded" in output
        assert "DISCARDS" not in output
        assert set(_column_types().values()) == {"vector(768)"}

    def test_dry_run_reports_the_plan_without_changing_the_schema(
        self, monkeypatch
    ) -> None:
        """``--dry-run`` must print the plan + non-NULL counts and return before
        any DDL: schema and stored vectors stay exactly as they were."""
        import persistence.management.commands.align_embedding_dimensions as cmd
        from persistence.models import Requirement
        from persistence.tests.factories import (
            active_tenant,
            make_requirement,
            make_workspace,
        )

        monkeypatch.setattr(cmd, "EMBEDDING_VECTOR_DIMENSIONS", 768)

        with active_tenant() as tenant:
            workspace = make_workspace(tenant)
            requirement = make_requirement(workspace)
            Requirement.unscoped.filter(pk=requirement.pk).update(
                embedding=[0.1] * 384
            )

            out = StringIO()
            call_command(
                "align_embedding_dimensions",
                "--dry-run",
                stdout=out,
                stderr=out,
            )
            output = out.getvalue()

            assert "vector(384) -> vector(768)" in output
            assert "Requirement.embedding: 1 row(s)" in output
            assert "--dry-run: no changes made" in output
            # Nothing ran: the schema is untouched and the vector survives.
            assert set(_column_types().values()) == {"vector(384)"}
            assert (
                Requirement.unscoped.get(pk=requirement.pk).embedding is not None
            )

    def test_second_run_is_a_no_op(self, monkeypatch) -> None:
        import persistence.management.commands.align_embedding_dimensions as cmd

        monkeypatch.setattr(cmd, "EMBEDDING_VECTOR_DIMENSIONS", 768)

        first = _run()
        second = _run()

        assert "vector(384) -> vector(768)" in first
        assert "idempotent no-op" not in first
        assert "idempotent no-op" in second
        assert set(_column_types().values()) == {"vector(768)"}

    def test_preserves_vectors_by_resizing_them_in_place(self, monkeypatch) -> None:
        """#2211: a resize must not discard stored vectors.

        pgvector cannot cast between widths, so the command reads the old
        literal, zero-pads it to the target width and writes it back. The
        vector survives; cosine similarity is unchanged by zero-padding.
        """
        import persistence.management.commands.align_embedding_dimensions as cmd
        from persistence.models import Requirement
        from persistence.tests.factories import active_tenant, make_requirement, make_workspace

        monkeypatch.setattr(cmd, "EMBEDDING_VECTOR_DIMENSIONS", 768)

        with active_tenant() as tenant:
            workspace = make_workspace(tenant)
            requirement = make_requirement(workspace)
            Requirement.unscoped.filter(pk=requirement.pk).update(
                embedding=[0.1] * 384
            )
            assert Requirement.unscoped.get(pk=requirement.pk).embedding is not None

            output = _run()

            assert "DISCARDS" not in output
            assert "resized in place" in output
            assert "Requirement.embedding: 1 row(s)" in output
            assert "preserved 1 vector" in output
            stored = Requirement.unscoped.get(pk=requirement.pk).embedding
            assert stored is not None
            assert len(stored) == 768
            assert [round(value, 4) for value in stored[:384]] == [0.1] * 384
            assert all(value == 0.0 for value in stored[384:])

    def test_preserves_a_memory_entry_vector_across_the_resize(
        self, monkeypatch
    ) -> None:
        """#2211 regression: MemoryEntry was the column the old command silently
        emptied, and the backfill could not restore it."""
        import persistence.management.commands.align_embedding_dimensions as cmd
        from memory.models import MemoryEntry
        from persistence.tests.factories import (
            active_tenant,
            make_user,
            make_workspace,
        )

        monkeypatch.setattr(cmd, "EMBEDDING_VECTOR_DIMENSIONS", 768)

        with active_tenant() as tenant:
            user = make_user(tenant)
            entry = MemoryEntry.objects.create(
                tenant_id=tenant.id,
                scope=MemoryEntry.SCOPE_USER,
                user_id=user.id,
                content="a fact that must survive the resize",
                embedding=[0.2] * 384,
            )

            output = _run()

            entry.refresh_from_db()
            assert entry.embedding is not None
            assert len(entry.embedding) == 768
            assert [round(value, 4) for value in entry.embedding[:384]] == [0.2] * 384
            assert "MemoryEntry.embedding: 1 row(s)" in output
            assert "preserved 1 vector" in output

    def test_unparseable_vector_is_left_null_and_named_in_the_report(
        self, monkeypatch
    ) -> None:
        """#2211 recovery contract: the command never claims a vector it lost.

        A literal that cannot be resized cannot be carried across the width
        change, so that row becomes NULL. The command is Layer 0 and does not
        call the embedding provider itself — it reports the count and names
        ``backfill_embeddings --force`` as the documented recovery path (that
        command's NULL-fill / ``--force`` behaviour is covered by
        ``application/tests/test_backfill_embeddings_command.py``).
        """
        import persistence.management.commands.align_embedding_dimensions as cmd
        from persistence.models import Requirement
        from persistence.tests.factories import (
            active_tenant,
            make_requirement,
            make_workspace,
        )

        monkeypatch.setattr(cmd, "EMBEDDING_VECTOR_DIMENSIONS", 768)

        real_resize = cmd._resize_vector_text

        def _fake_resize(raw: str, dimensions: int) -> str:
            # pgvector's text form is "[0.7,0.7,...]"; treat one row as corrupt.
            if raw.lstrip().startswith("[0.7"):
                raise ValueError("corrupt vector literal")
            return real_resize(raw, dimensions)

        monkeypatch.setattr(cmd, "_resize_vector_text", _fake_resize)

        with active_tenant() as tenant:
            workspace = make_workspace(tenant)
            healthy = make_requirement(workspace)
            corrupt = make_requirement(workspace)
            Requirement.unscoped.filter(pk=healthy.pk).update(embedding=[0.1] * 384)
            Requirement.unscoped.filter(pk=corrupt.pk).update(embedding=[0.7] * 384)

            output = _run()

            # The parseable row is still carried over (the #2211 fix).
            kept = Requirement.unscoped.get(pk=healthy.pk).embedding
            assert kept is not None and len(kept) == 768
            assert [round(value, 4) for value in kept[:384]] == [0.1] * 384
            assert "preserved 1 vector" in output

            # The unparseable row is NULL — reported, not silently dropped.
            assert Requirement.unscoped.get(pk=corrupt.pk).embedding is None
            assert "Requirement.embedding: 1 unparseable vector(s) left NULL." in output
            assert "1 unparseable vector(s) left NULL; run" in output
            assert "`python manage.py backfill_embeddings --force`" in output
            # No false success claim for the row it could not carry over.
            assert "Re-embedded" not in output

            assert set(_column_types().values()) == {"vector(768)"}

    def test_raises_when_a_column_is_absent_and_tells_you_to_migrate(
        self, monkeypatch
    ) -> None:
        import persistence.management.commands.align_embedding_dimensions as cmd

        real = embedding_columns()
        ghost = real[0]._replace(
            label="Ghost.embedding", table="pl_does_not_exist", column="embedding"
        )
        monkeypatch.setattr(cmd, "embedding_columns", lambda: [ghost, *real[1:]])

        with pytest.raises(CommandError, match="migrate"):
            _run()

    def test_ownership_refusal_is_an_actionable_command_error(
        self, monkeypatch
    ) -> None:
        """GitHub #1053: a least-privilege run must explain *itself*.

        The shipped deployment hands the app services the ``reqogniloom_app``
        role, which does not own the embedding tables or their HNSW indexes, so
        the DDL raises ``ProgrammingError: must be owner of index
        mem_entry_embedding_hnsw``. That text is a Postgres internal an operator
        cannot act on — the fix is *which role they ran as*, not anything they
        typed. The command must translate it into a ``CommandError`` that names
        the cause and both supported fixes.
        """
        from django.db.utils import ProgrammingError

        import persistence.management.commands.align_embedding_dimensions as cmd

        monkeypatch.setattr(cmd, "EMBEDDING_VECTOR_DIMENSIONS", 768)

        original = cmd.connection.cursor

        class _OwnershipDeniedCursor:
            """Cursor wrapper that refuses the first DDL like the app role would.

            Only DDL is refused. The introspection SELECTs still run, which is
            what the real least-privilege role can do — it reads the catalog
            fine, it just cannot own what it finds there.
            """

            def __init__(self, inner) -> None:
                self._inner = inner

            def __getattr__(self, name):
                return getattr(self._inner, name)

            def __enter__(self):
                self._inner.__enter__()
                return self

            def __exit__(self, *exc_info):
                return self._inner.__exit__(*exc_info)

            def execute(self, sql, params=None):
                if sql.lstrip().upper().startswith(("DROP INDEX", "CREATE INDEX", "ALTER TABLE")):
                    raise ProgrammingError("must be owner of index mem_entry_embedding_hnsw")
                return self._inner.execute(sql, params)

        monkeypatch.setattr(
            cmd.connection, "cursor", lambda *a, **kw: _OwnershipDeniedCursor(original(*a, **kw))
        )

        with pytest.raises(CommandError) as excinfo:
            _run()

        message = str(excinfo.value)
        # The cause is named, and the raw driver text is passed through so an
        # operator can correlate it with the Postgres log.
        assert "not the owner" in message
        assert "must be owner of index mem_entry_embedding_hnsw" in message
        # Both supported fixes are offered, with the exact knobs each needs.
        assert "docker compose run --rm migrate" in message
        assert "DB_USER" in message and "DB_PASSWORD" in message
        assert "DB_APP_USER" in message and "DB_APP_PASSWORD" in message
        # The original exception is preserved for a traceback.
        assert isinstance(excinfo.value.__cause__, ProgrammingError)

    def test_non_ownership_database_error_is_not_laundered(self, monkeypatch) -> None:
        """A genuine SQL fault must still surface as itself.

        The #1053 handler catches ``DatabaseError`` broadly (the psycopg
        subclass for SQLSTATE 42501 is version-dependent), so the message
        marker is the only thing keeping an unrelated fault from being reported
        as "check your credentials".
        """
        from django.db.utils import ProgrammingError

        import persistence.management.commands.align_embedding_dimensions as cmd

        monkeypatch.setattr(cmd, "EMBEDDING_VECTOR_DIMENSIONS", 768)

        original = cmd.connection.cursor

        class _BrokenSqlCursor:
            def __init__(self, inner) -> None:
                self._inner = inner

            def __getattr__(self, name):
                return getattr(self._inner, name)

            def __enter__(self):
                self._inner.__enter__()
                return self

            def __exit__(self, *exc_info):
                return self._inner.__exit__(*exc_info)

            def execute(self, sql, params=None):
                if sql.lstrip().upper().startswith(("DROP INDEX", "CREATE INDEX", "ALTER TABLE")):
                    raise ProgrammingError('relation "pl_ghost" does not exist')
                return self._inner.execute(sql, params)

        monkeypatch.setattr(
            cmd.connection, "cursor", lambda *a, **kw: _BrokenSqlCursor(original(*a, **kw))
        )

        with pytest.raises(ProgrammingError, match="does not exist"):
            _run()
