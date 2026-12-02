"""
admin_ops — BackupService tests (REQ-L1-046).

Covers:

* admin-gate: every public method rejects editor / viewer / empty-roles.
* input validation: unknown ``backup_type`` raises ``ValueError``.
* integration (DB-backed): create / list / get / delete round-trips,
  AuditLog writes, and the failure-recording path.

The ``dumpdata`` call inside :class:`BackupService.create_backup` is
monkeypatched to a deterministic stub for the integration tests — the
real command would dump the entire test database, which makes
assertions on the file content fragile across schema changes.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import logging
import os
from uuid import uuid4

import pytest

from admin_ops.models import BackupMetadata, BackupStatus, BackupType
from admin_ops.services import BackupService
from admin_ops.services.exceptions import BackupNotFoundError, BackupStorageError
from admin_ops.services.paths import absolute_backup_path, backup_root
from application.base import PermissionDeniedError
from auth_tenancy.context import AuthContext, AuthMethod

from .conftest import active_tenant

# ---------------------------------------------------------------------------
# Fixtures local to this file
# ---------------------------------------------------------------------------

# Issue #2151: structured per-phase timing tail of the backup log lines.
_BACKUP_LOGGER = "admin_ops.services.backup_service"
_PHASES_MARKER = "phases_ms="


def _phase_records(caplog, prefix: str) -> list[logging.LogRecord]:
    """Return the captured records whose message starts with ``prefix``."""
    return [
        record
        for record in caplog.records
        if record.name == _BACKUP_LOGGER
        and record.getMessage().startswith(prefix)
    ]


def _phases_from(record: logging.LogRecord) -> dict[str, float]:
    """Parse the ``phases_ms={...}`` JSON tail of one log record."""
    message = record.getMessage()
    assert _PHASES_MARKER in message, message
    return json.loads(message.split(_PHASES_MARKER, 1)[1].strip())


@pytest.fixture
def svc() -> BackupService:
    """A fresh, stateless :class:`BackupService` for every test."""
    return BackupService()


@pytest.fixture
def fake_dumpdata(monkeypatch):
    """Stub ``dumpdata`` to write a known, tiny JSON payload.

    Replaces the real Django management command with a closure that
    writes the empty-array JSON ``[]`` to the ``stdout=`` buffer the
    service supplies. Returns the raw payload bytes so tests can prove the
    stored ``.json.gz`` decompresses back to exactly this content.
    """

    payload = b"[]\n"

    def fake_call(*args, **kwargs):
        stdout = kwargs.get("stdout")
        if stdout is not None:
            stdout.write(payload.decode("utf-8"))

    monkeypatch.setattr(
        "admin_ops.services.backup_service.call_command", fake_call
    )
    return payload


# ---------------------------------------------------------------------------
# Unit tests — admin gate (no DB)
# ---------------------------------------------------------------------------


def test_create_backup_rejects_editor(svc, regular_ctx):
    """An editor caller is denied at the gate before any DB write."""
    with pytest.raises(PermissionDeniedError):
        svc.create_backup(regular_ctx)


def test_create_backup_rejects_viewer(svc, viewer_ctx):
    """A viewer caller is denied at the gate before any DB write."""
    with pytest.raises(PermissionDeniedError):
        svc.create_backup(viewer_ctx)


def test_create_backup_rejects_empty_roles(svc, empty_roles_ctx):
    """An empty-roles caller is denied at the gate."""
    with pytest.raises(PermissionDeniedError):
        svc.create_backup(empty_roles_ctx)


def test_list_backups_rejects_editor(svc, regular_ctx):
    """list_backups is admin-only."""
    with pytest.raises(PermissionDeniedError):
        svc.list_backups(regular_ctx)


def test_get_backup_rejects_viewer(svc, viewer_ctx):
    """get_backup is admin-only."""
    with pytest.raises(PermissionDeniedError):
        svc.get_backup(viewer_ctx, uuid4())


def test_delete_backup_rejects_editor(svc, regular_ctx):
    """delete_backup is admin-only."""
    with pytest.raises(PermissionDeniedError):
        svc.delete_backup(regular_ctx, uuid4())


# ---------------------------------------------------------------------------
# Unit tests — read paths (DB-backed, with no rows)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_create_backup_rejects_unknown_type(svc, admin_ctx, admin_user, tenant_a):
    """An invalid ``backup_type`` raises ValueError before any DB write."""
    with active_tenant(tenant_a), pytest.raises(ValueError):
        svc.create_backup(admin_ctx, backup_type="bogus")
    assert BackupMetadata.objects.count() == 0


@pytest.mark.django_db
def test_list_backups_returns_empty_when_no_rows(svc, admin_ctx, admin_user, tenant_a):
    """With no backups in the table, list_backups returns []."""
    with active_tenant(tenant_a):
        assert svc.list_backups(admin_ctx) == []


@pytest.mark.django_db
def test_get_backup_raises_not_found(svc, admin_ctx, admin_user, tenant_a):
    """An unknown id raises BackupNotFoundError."""
    with active_tenant(tenant_a):
        with pytest.raises(BackupNotFoundError):
            svc.get_backup(admin_ctx, uuid4())


@pytest.mark.django_db
def test_delete_backup_returns_false_for_unknown_id(svc, admin_ctx, admin_user, tenant_a):
    """Deleting a non-existent id returns False (idempotent)."""
    with active_tenant(tenant_a):
        assert svc.delete_backup(admin_ctx, uuid4()) is False


# ---------------------------------------------------------------------------
# Integration tests — DB-backed, exercise the full service surface
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_create_backup_persists_row_and_file(
    svc, admin_ctx, admin_user, tenant_a, tmp_backups_dir, fake_dumpdata
):
    """create_backup writes the row, the gzip file, the checksum, and an audit entry."""
    with active_tenant(tenant_a):
        row = svc.create_backup(admin_ctx, backup_type=BackupType.FULL)
        # Row-level expectations.
        assert isinstance(row, BackupMetadata)
        assert row.status == BackupStatus.COMPLETED
        assert row.backup_type == BackupType.FULL
        assert row.file_path is not None
        assert row.file_size_bytes is not None and row.file_size_bytes > 0
        assert row.completed_at is not None
        assert row.created_by_id == admin_user.id
        # File-level expectations (issue #823: stored gzip-compressed).
        assert row.file_path.endswith(".json.gz"), row.file_path
        abs_path = absolute_backup_path(row.file_path)
        assert os.path.isfile(abs_path)
        with open(abs_path, "rb") as fh:
            stored = fh.read()
        # The checksum and size describe the bytes actually on disk, and the
        # file is a real gzip stream that round-trips to the dump payload.
        assert hashlib.sha256(stored).hexdigest() == row.checksum_sha256
        assert len(stored) == row.file_size_bytes
        with gzip.open(abs_path, "rb") as fh:
            assert fh.read() == fake_dumpdata


@pytest.mark.django_db
def test_create_backup_streams_dumpdata_instead_of_buffering(
    svc, admin_ctx, tenant_a, tmp_backups_dir, monkeypatch
):
    """#2175: dumpdata writes into a streaming gzip sink, never a StringIO.

    The previous path buffered the whole dump, then made a second full
    ``gzip.compress`` copy, then a third pass for the checksum. Streaming means
    the command receives a text stream that compresses straight to disk, so the
    payload is never materialised in memory.
    """
    payload = b"[" + b",".join(b"{}" for _ in range(2000)) + b"]\n"
    seen: dict[str, object] = {}

    def fake_dumpdata(*args, **kwargs):
        stdout = kwargs.get("stdout")
        seen["stdout_type"] = type(stdout)
        # Write in several pieces: a buffering implementation would still work,
        # but the type assertion below pins that we do not hand it a StringIO.
        text = payload.decode("utf-8")
        for start in range(0, len(text), 512):
            stdout.write(text[start : start + 512])

    monkeypatch.setattr(
        "admin_ops.services.backup_service.call_command", fake_dumpdata
    )

    with active_tenant(tenant_a):
        row = svc.create_backup(admin_ctx)

    assert seen["stdout_type"] is io.TextIOWrapper
    with gzip.open(absolute_backup_path(row.file_path), "rb") as fh:
        assert fh.read() == payload


@pytest.mark.django_db
def test_create_backup_removes_temp_file_when_dump_fails(
    svc, admin_ctx, tenant_a, tmp_backups_dir, monkeypatch
):
    """#2175: a failing dump leaves neither a temp nor a published file."""

    def boom(*args, **kwargs):
        raise RuntimeError("mid-stream failure")

    monkeypatch.setattr("admin_ops.services.backup_service.call_command", boom)

    with active_tenant(tenant_a):
        with pytest.raises(RuntimeError):
            svc.create_backup(admin_ctx)

    leftovers = os.listdir(backup_root())
    assert [name for name in leftovers if name.endswith(".tmp")] == []
    assert [name for name in leftovers if name.endswith(".json.gz")] == []


@pytest.mark.django_db
def test_create_backup_logs_phase_timings(
    svc, admin_ctx, admin_user, tenant_a, tmp_backups_dir, fake_dumpdata, caplog
):
    """Issue #2151: the success line carries a per-phase ``phases_ms`` split.

    A 44 s synchronous backup must say *where* the time went. The existing
    ``created backup id=… size=…`` prefix stays intact (log greps), the
    phase breakdown is appended as JSON.
    """
    with caplog.at_level(logging.INFO, logger=_BACKUP_LOGGER):
        with active_tenant(tenant_a):
            row = svc.create_backup(admin_ctx, backup_type=BackupType.FULL)

    records = _phase_records(caplog, "BackupService: created backup")
    assert len(records) == 1, [r.getMessage() for r in records]
    message = records[0].getMessage()
    # The pre-existing wording is the prefix — unchanged for greps.
    assert message.startswith(f"BackupService: created backup id={row.id} size=")
    assert records[0].levelno == logging.INFO

    phases = _phases_from(records[0])
    assert set(phases) == {"dumpdata", "gzip", "sha256", "persist", "total"}
    for name, value in phases.items():
        assert isinstance(value, int | float), (name, value)
        assert value >= 0, (name, value)
    assert phases["total"] >= max(
        value for name, value in phases.items() if name != "total"
    )


@pytest.mark.django_db
def test_create_backup_logs_phase_timings_when_gzip_fails(
    svc, admin_ctx, admin_user, tenant_a, tmp_backups_dir, fake_dumpdata,
    monkeypatch, caplog,
):
    """Issue #2151: a *failing* backup still logs the phases seen so far.

    A backup that is slow and then dies is exactly the case the phase split
    has to make diagnosable, so the generic failure path logs the same
    ``phases_ms`` shape — including the phase that raised.
    """

    def boom(*args, **kwargs):
        raise RuntimeError("simulated gzip failure")

    # #2175: the payload is no longer materialised with `gzip.compress`; the
    # gzip phase now closes a streaming writer, so fail there — the same point
    # in the pipeline (dump finished, compression finalisation failed).
    monkeypatch.setattr(
        "admin_ops.services.backup_service._StreamingDump.close_stream", boom
    )

    with caplog.at_level(logging.WARNING, logger=_BACKUP_LOGGER):
        with active_tenant(tenant_a):
            with pytest.raises(RuntimeError):
                svc.create_backup(admin_ctx)

    records = _phase_records(caplog, "BackupService: backup ")
    failed = [r for r in records if "failed phases_ms=" in r.getMessage()]
    assert len(failed) == 1, [r.getMessage() for r in records]
    assert failed[0].levelno == logging.WARNING

    phases = _phases_from(failed[0])
    # ``dumpdata`` finished, ``gzip`` is the phase that raised (reported with
    # the time it ran before failing), ``total`` covers the whole attempt.
    assert "dumpdata" in phases
    assert "gzip" in phases
    assert "total" in phases
    assert phases["total"] >= max(
        value for name, value in phases.items() if name != "total"
    )

    # Failure accounting is untouched.
    assert BackupMetadata.objects.filter(status=BackupStatus.FAILED).count() == 1


@pytest.mark.django_db
def test_stored_backup_is_loadable_by_django_loaddata(
    svc, admin_ctx, tenant_a, tmp_backups_dir, fake_dumpdata
):
    """The stored ``.json.gz`` is accepted by Django's ``loaddata`` (#823).

    Django detects the ``.gz`` suffix and decompresses transparently, so the
    restore path needs no change — this pins that assumption against a future
    suffix/format regression.
    """
    from django.core.management import call_command

    with active_tenant(tenant_a):
        row = svc.create_backup(admin_ctx, backup_type=BackupType.FULL)

    abs_path = absolute_backup_path(row.file_path)
    # The stubbed dump is an empty array, so loading it inserts nothing and
    # must not raise. A format Django could not read would fail here.
    call_command("loaddata", abs_path, verbosity=0)


@pytest.mark.django_db
def test_create_backup_writes_audit_entry(
    svc, admin_ctx, admin_user, tenant_a, tmp_backups_dir, fake_dumpdata
):
    """create_backup produces an AuditEntry with operation_kind='backup.create'."""
    from audit.models import AuditEntry

    with active_tenant(tenant_a):
        row = svc.create_backup(admin_ctx)
        entries = list(
            AuditEntry.objects.filter(
                entity_id=row.id, entity_type="BackupMetadata"
            )
        )
    assert len(entries) == 1
    entry = entries[0]
    assert entry.op == "create"
    assert entry.actor == str(admin_user.id)
    assert entry.actor_type == "user"
    # v1 audit writer ignores ``details``; the operation_kind lives in
    # ``change_reason`` for grep-ability.
    assert entry.change_reason.startswith("backup.create ")
    assert f"backup_type={BackupType.FULL}" in entry.change_reason


@pytest.mark.django_db
def test_create_backup_rejects_invalid_type_audits_nothing(
    svc, admin_ctx, admin_user, tenant_a
):
    """A ValueError on bad type does NOT write an audit row."""
    from audit.models import AuditEntry

    with active_tenant(tenant_a):
        with pytest.raises(ValueError):
            svc.create_backup(admin_ctx, backup_type="bogus")
        # The audit query is inside the active_tenant block so the
        # tenant-isolating manager can resolve the tenant.
        assert (
            AuditEntry.objects.filter(entity_type="BackupMetadata").count()
            == 0
        )


@pytest.mark.django_db
def test_list_backups_returns_rows_newest_first(
    svc, admin_ctx, admin_user, tenant_a, tmp_backups_dir, fake_dumpdata
):
    """list_backups orders by -created_at and respects the limit."""
    with active_tenant(tenant_a):
        first = svc.create_backup(admin_ctx)
        second = svc.create_backup(admin_ctx)
        third = svc.create_backup(admin_ctx)
        rows = svc.list_backups(admin_ctx, limit=10)
    assert [r.id for r in rows] == [third.id, second.id, first.id]


@pytest.mark.django_db
def test_get_backup_returns_row(
    svc, admin_ctx, admin_user, tenant_a, tmp_backups_dir, fake_dumpdata
):
    """get_backup returns the row that was created."""
    with active_tenant(tenant_a):
        created = svc.create_backup(admin_ctx)
        got = svc.get_backup(admin_ctx, created.id)
    assert got.id == created.id
    assert got.status == BackupStatus.COMPLETED


@pytest.mark.django_db
def test_delete_backup_removes_row_file_and_audits(
    svc, admin_ctx, admin_user, tenant_a, tmp_backups_dir, fake_dumpdata
):
    """delete_backup removes the row, the file, and writes a delete audit entry."""
    from audit.models import AuditEntry

    with active_tenant(tenant_a):
        row = svc.create_backup(admin_ctx)
        file_abs = absolute_backup_path(row.file_path)
        assert os.path.isfile(file_abs)

        deleted = svc.delete_backup(admin_ctx, row.id)
        assert deleted is True
        assert not os.path.isfile(file_abs)
        assert not BackupMetadata.objects.filter(pk=row.id).exists()

        delete_entries = list(
            AuditEntry.objects.filter(
                entity_id=row.id,
                entity_type="BackupMetadata",
                op="delete",
            )
        )
    assert len(delete_entries) == 1
    assert delete_entries[0].change_reason.startswith("backup.delete ")


@pytest.mark.django_db
def test_delete_backup_unknown_id_does_not_audit(
    svc, admin_ctx, admin_user, tenant_a, tmp_backups_dir
):
    """A no-op delete does NOT produce an audit row (idempotent)."""
    from audit.models import AuditEntry

    with active_tenant(tenant_a):
        assert svc.delete_backup(admin_ctx, uuid4()) is False
        assert (
            AuditEntry.objects.filter(
                entity_type="BackupMetadata", op="delete"
            ).count()
            == 0
        )


@pytest.mark.django_db
def test_create_backup_records_failure_row_when_dumpdata_raises(
    svc, admin_ctx, admin_user, tenant_a, tmp_backups_dir, monkeypatch
):
    """When dumpdata raises, a 'failed' row is recorded (best-effort)."""

    def boom(*args, **kwargs):
        raise RuntimeError("simulated dumpdata failure")

    monkeypatch.setattr(
        "admin_ops.services.backup_service.call_command", boom
    )

    with active_tenant(tenant_a):
        with pytest.raises(RuntimeError):
            svc.create_backup(admin_ctx)

    # The failure-recording path inserted a row with status='failed'.
    failed = BackupMetadata.objects.filter(status=BackupStatus.FAILED)
    assert failed.count() == 1
    assert "simulated dumpdata failure" in failed.first().error_message


@pytest.mark.django_db
def test_create_backup_maps_permission_error_to_backup_storage_error(
    svc, admin_ctx, admin_user, tenant_a, tmp_backups_dir, monkeypatch, caplog
):
    """GitHub #37: an unwritable backup directory must raise a clean,
    actionable :class:`BackupStorageError` instead of leaking the raw
    ``PermissionError`` ("Permission denied: /app/backups/") to callers.
    """

    def boom(*args, **kwargs):
        raise PermissionError("Permission denied: '/app/backups/'")

    monkeypatch.setattr("admin_ops.services.backup_service.os.makedirs", boom)

    with caplog.at_level(logging.ERROR, logger=_BACKUP_LOGGER):
        with active_tenant(tenant_a):
            with pytest.raises(BackupStorageError) as exc_info:
                svc.create_backup(admin_ctx)

    # The clean message never repeats the raw OS error text.
    assert "Permission denied" not in str(exc_info.value)
    assert "BACKUP_DIR" in str(exc_info.value)

    # Issue #2151: the error line still carries the phases_ms shape. Since
    # #2175 the directory is probed before the dump (the temp file must live on
    # the target filesystem), so an unwritable directory now fails before any
    # phase ran — no dump is wasted on a location that cannot store it.
    records = _phase_records(caplog, "BackupService: backup directory")
    assert len(records) == 1, [r.getMessage() for r in records]
    phases = _phases_from(records[0])
    assert "total" in phases
    assert phases["total"] >= max(
        (value for name, value in phases.items() if name != "total"),
        default=0.0,
    )

    # Best-effort failure accounting still ran.
    failed = BackupMetadata.objects.filter(status=BackupStatus.FAILED)
    assert failed.count() == 1


def test_backup_root_honours_backup_dir_env_var(monkeypatch, tmp_path):
    """GitHub #37: ``BACKUP_DIR`` overrides MEDIA_ROOT/BASE_DIR so an
    operator can point backups at a writable mount."""
    override = str(tmp_path / "custom-backups")
    monkeypatch.setenv("BACKUP_DIR", override)
    assert backup_root() == override
