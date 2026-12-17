"""S0.3-A / L0-001: retention works with the append-only trigger installed.

Before the fix, ``PartitionDropper.drop_partition()`` issued a raw ``DELETE``
against ``audit_entry``. Migration 0002 installs a BEFORE DELETE append-only
trigger, so that DELETE failed on the first row: the archive exported the same
old rows again every month while retention never removed anything. There was no
test exercising the drop path against a migrated database.

These tests pin the repaired path: the maintenance function removes the rows,
the trigger survives enabled, and a second export finds nothing to re-export.

They also pin the #2518 hardening of ``audit/archive.py``: the export streams
instead of buffering the whole archive in RAM (H-01/H-106), archived lines keep
the entry id and structured details after the source rows are purged (H-02),
and the file Cold Storage backend only publishes a complete archive (H-03).
"""
from __future__ import annotations

import gzip
import inspect
import json
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from django.db import connection, transaction
from django.utils import timezone

from audit.archive import ColdStorageAdapter, ExportOrchestrator, PartitionDropper
from audit.models import AuditEntry

from .conftest import make_entry

_IS_POSTGRES = connection.vendor == "postgresql"
_pg_only = pytest.mark.skipif(not _IS_POSTGRES, reason="PostgreSQL-only assertion")

_TRIGGER_NAME = "trg_audit_entry_append_only"
_RETENTION_YEARS = 2


def _cutoff() -> datetime:
    """Return the retention cutoff (entries older than this are archived)."""
    return timezone.now() - timedelta(days=365 * _RETENTION_YEARS)


def _insert_entry(
    tenant,
    *,
    timestamp,
    source: str = "rest",
    details: dict | None = None,
) -> uuid.UUID:
    """Insert an AuditEntry with an explicit, possibly backdated timestamp.

    ``timestamp`` is ``auto_now_add`` and the append-only guard blocks ORM
    updates, so fixture setup uses a raw INSERT. The trigger is BEFORE UPDATE OR
    DELETE, so INSERTs are unaffected. This is test-only setup code, not a
    production data path.
    """
    entry_id = uuid.uuid4()
    now = timezone.now()
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO public.audit_entry (
                id, tenant_id, created_at, modified_at, version,
                actor, actor_type, op, entity_type, entity_id,
                timestamp, source, details
            ) VALUES (%s, %s, %s, %s, 1, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
            """,
            [
                entry_id,
                tenant.id,
                now,
                now,
                "retention-test",
                "user",
                "create",
                "Requirement",
                uuid.uuid4(),
                timestamp,
                source,
                json.dumps(details) if details is not None else None,
            ],
        )
    return entry_id


def _read_archive(path: Path) -> list[dict]:
    """Return the JSON-Lines records of a written archive file."""
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


class _FailingStream:
    """Readable binary stream that yields one chunk, then fails."""

    def __init__(self, first_chunk: bytes) -> None:
        self._chunk = first_chunk

    def read(self, size: int = -1) -> bytes:
        if self._chunk:
            chunk, self._chunk = self._chunk, b""
            return chunk
        raise OSError("simulated crash mid-upload")


def _append_only_trigger_state() -> str | None:
    """Return pg_trigger.tgenabled for the append-only trigger, or None if gone.

    ``'O'`` means enabled in origin mode; ``'D'`` means disabled.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT tgenabled FROM pg_trigger
             WHERE tgname = %s AND tgrelid = 'public.audit_entry'::regclass
            """,
            [_TRIGGER_NAME],
        )
        row = cursor.fetchone()
    return row[0] if row else None


def test_drop_partition_calls_the_maintenance_function_not_a_raw_delete() -> None:
    """Cheap static guard: the raw DELETE path must not come back."""
    source = inspect.getsource(PartitionDropper)
    assert "DELETE FROM audit_entry" not in source
    assert "purge_entries_before" in PartitionDropper._PURGE_SQL
    assert "DELETE FROM" not in PartitionDropper._PURGE_SQL


@_pg_only
@pytest.mark.django_db(transaction=True)
def test_retention_exports_once_purges_and_keeps_trigger_enabled(
    tenant_a, tmp_path
) -> None:
    """The core L0-001 regression: export exactly one row, drop it once, no re-export."""
    cutoff = _cutoff()
    old_id = _insert_entry(tenant_a, timestamp=cutoff - timedelta(days=1))
    keep_id = _insert_entry(tenant_a, timestamp=cutoff + timedelta(days=1))

    # Precondition: the mandatory append-only trigger is present and enabled.
    assert _append_only_trigger_state() == "O"

    orchestrator = ExportOrchestrator(ColdStorageAdapter(f"file://{tmp_path}"))
    first = orchestrator.export(
        cutoff_timestamp=cutoff,
        year=cutoff.year,
        month=cutoff.month,
    )
    assert first.outcome == "success"
    assert first.entry_count == 1, "exactly one expired entry must be exported"

    deleted = PartitionDropper.drop_partition(cutoff_timestamp=cutoff)
    assert deleted == 1

    assert not AuditEntry.unscoped.filter(pk=old_id).exists()
    assert AuditEntry.unscoped.filter(pk=keep_id).exists(), "recent rows are untouched"
    assert _append_only_trigger_state() == "O", "the purge must leave the trigger enabled"

    second_month = cutoff.month % 12 + 1
    second = orchestrator.export(
        cutoff_timestamp=cutoff,
        year=cutoff.year,
        month=second_month,
    )
    assert second.outcome == "skipped"
    assert second.entry_count == 0, "expired rows must not be re-exported next month"


@_pg_only
@pytest.mark.django_db(transaction=True)
def test_purge_is_idempotent_and_trigger_survives(tenant_a) -> None:
    """Running retention twice is safe: the second call deletes nothing."""
    cutoff = _cutoff()
    _insert_entry(tenant_a, timestamp=cutoff - timedelta(days=1))

    assert PartitionDropper.drop_partition(cutoff_timestamp=cutoff) == 1
    assert _append_only_trigger_state() == "O"

    assert PartitionDropper.drop_partition(cutoff_timestamp=cutoff) == 0
    assert _append_only_trigger_state() == "O"


@_pg_only
@pytest.mark.django_db(transaction=True)
def test_raw_delete_is_still_rejected(tenant_a) -> None:
    """The trigger remains authoritative; only the maintenance function may purge."""
    entry = make_entry(tenant_a)
    with pytest.raises(Exception, match="append-only|DELETE is not permitted"):
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM public.audit_entry WHERE id = %s", [entry.pk]
                )
    assert _append_only_trigger_state() == "O"


# ---------------------------------------------------------------------------
# #2518 hardening of audit/archive.py
# ---------------------------------------------------------------------------


@_pg_only
@pytest.mark.django_db(transaction=True)
def test_export_preserves_entry_identity_and_details(tenant_a, tmp_path) -> None:
    """H-02: an archived line stays a complete record after the rows are purged."""
    cutoff = _cutoff()
    details = {"baseline_drift": [{"baseline_id": "b-1", "fields": ["title"]}]}
    entry_id = _insert_entry(
        tenant_a, timestamp=cutoff - timedelta(days=1), details=details
    )

    orchestrator = ExportOrchestrator(ColdStorageAdapter(f"file://{tmp_path}"))
    job_log = orchestrator.export(
        cutoff_timestamp=cutoff,
        year=cutoff.year,
        month=cutoff.month,
    )
    assert job_log.outcome == "success"

    records = _read_archive(tmp_path / job_log.partition)
    assert len(records) == 1
    assert records[0]["id"] == str(entry_id), "the entry identity must survive the purge"
    assert records[0]["details"] == details, "the structured payload must survive the purge"


@_pg_only
@pytest.mark.django_db(transaction=True)
def test_archive_build_spools_to_disk_instead_of_buffering_in_ram(
    tenant_a, monkeypatch, tmp_path
) -> None:
    """H-01/H-106: the compressed archive must not be held in RAM as one blob."""
    cutoff = _cutoff()
    _insert_entry(tenant_a, timestamp=cutoff - timedelta(days=1))
    # Force the rollover threshold below a single archive record.
    monkeypatch.setattr(ExportOrchestrator, "_SPOOL_MAX_MEMORY", 1)

    orchestrator = ExportOrchestrator(ColdStorageAdapter(f"file://{tmp_path}"))
    stream, count = orchestrator._build_archive(cutoff)
    try:
        assert count == 1
        # ``_rolled`` is SpooledTemporaryFile's own flag: True once the payload
        # has spilled to disk instead of staying in the in-memory buffer.
        assert stream._rolled, "the archive must spill to disk past the memory cap"
        payload = stream.read()
    finally:
        stream.close()

    records = [json.loads(line) for line in gzip.decompress(payload).decode().splitlines()]
    assert len(records) == 1, "the spilled archive must still be complete"


def test_file_upload_is_atomic_on_failure(tmp_path) -> None:
    """H-03: a crashed upload must not leave a truncated archive that counts as confirmed."""
    adapter = ColdStorageAdapter(f"file://{tmp_path}")

    with pytest.raises(ColdStorageAdapter.ColdStorageWriteError):
        adapter.upload("audit_2024_01.json.gz", _FailingStream(b"partial-bytes"))

    assert not (tmp_path / "audit_2024_01.json.gz").exists(), (
        "a failed upload must never publish a partial archive at the target path"
    )
    assert list(tmp_path.iterdir()) == [], "the temporary file must be cleaned up"

    # A failed re-upload must not clobber an already confirmed archive either.
    target = tmp_path / "audit_2024_01.json.gz"
    target.write_bytes(b"previous complete archive")
    with pytest.raises(ColdStorageAdapter.ColdStorageWriteError):
        adapter.upload("audit_2024_01.json.gz", _FailingStream(b"partial-bytes"))
    assert target.read_bytes() == b"previous complete archive"
