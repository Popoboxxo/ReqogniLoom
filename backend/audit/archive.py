"""
ARCH-L1-012 AuditLog — COMP-AL-003 ArchiveLifecycleManager.

Periodic Celery-Beat job that exports audit entries older than the configured
retention period to Cold Storage (S3-compatible) and drops the corresponding
DB partition after confirmed export (fail-safe).

Requirements:
- REQ-L2-AL-009 / REQ-L3-AL003-001 (periodic execution via Celery-Beat)
- REQ-L2-AL-009 / REQ-L3-AL003-002 (fail-safe: no deletion without confirmed export)
- REQ-L2-AL-009 / REQ-L3-AL003-003 (archive format: gzip JSON-Lines, audit_YYYY_MM.json.gz)

Architecture:
- docs/se/L1/Gesamtsystem/L2/AuditLogSystem/Components/
  COMP-AL-003_ArchiveLifecycleManager/L3_COMP-AL-003_ArchiveLifecycleManager_Architecture.md
- ADR-L3-AL003-01: Celery-Beat for decoupled, time-scheduled execution
- ADR-L3-AL003-02: Fail-Safe Export-before-Delete with checkpoint confirmation
- ADR-L3-AL003-03: Configurable Cold Storage backend and retention period

Interfaces:
- IF-AL-INT-002: consumes AuditLogQuery.get_entries_before() for export
- IF-AL-EXT-OUT-001: DDL partition-drop via Django connection (after confirmed export)
- IF-AL-EXT-OUT-002: Cold Storage write (S3-compatible via boto3 or file-based)

Configuration (Django settings / environment variables):
    AUDIT_COLD_STORAGE_BACKEND: URI for cold storage.
        - s3://bucket-name  → uses boto3 S3 client
        - file:///path      → writes to local filesystem (dev/test)
        - None / unset      → job logs a warning and skips (safe no-op)
    AUDIT_RETENTION_YEARS: int, default 2 (entries older than N years are archived)
"""
from __future__ import annotations

import contextlib
import gzip
import json
import logging
import os
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, BinaryIO

from django.conf import settings

from audit.models import AuditEntry
from audit.query import AuditLogQuery

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration helpers
# ---------------------------------------------------------------------------

_DEFAULT_RETENTION_YEARS = 2


def _get_cold_storage_backend() -> str | None:
    """Read cold storage URI from settings or environment.

    Returns:
        URI string such as 's3://my-bucket' or 'file:///tmp/audit',
        or None if not configured.
    """
    return getattr(settings, "AUDIT_COLD_STORAGE_BACKEND", None)


def _get_retention_years() -> int:
    """Read retention period from settings.

    Returns:
        Number of years before entries are eligible for archiving (default 2).
    """
    return int(getattr(settings, "AUDIT_RETENTION_YEARS", _DEFAULT_RETENTION_YEARS))


# ---------------------------------------------------------------------------
# ArchiveJobLog — structured log per export attempt
# ---------------------------------------------------------------------------


@dataclass
class ArchiveJobLog:
    """Structured record for a single archive export attempt.

    REQ-L3-AL003-002 AC: every attempt logged with timestamp, partition,
    outcome and error details.
    """

    job_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: str = field(
        default_factory=lambda: datetime.now(tz=UTC).isoformat()
    )
    partition: str = ""
    entry_count: int = 0
    outcome: str = "pending"  # 'success' | 'failure' | 'skipped'
    error_details: str | None = None
    cold_storage_location: str | None = None


# ---------------------------------------------------------------------------
# ColdStorageAdapter — ADR-L3-AL003-03
# ---------------------------------------------------------------------------


class ColdStorageAdapter:
    """Abstraction layer over Cold Storage backends.

    Supports:
        - ``s3://bucket`` → writes via boto3 (requires boto3 installed and
          AWS credentials in environment)
        - ``file:///path`` → writes to local filesystem (for dev/test)

    REQ-L3-AL003-002: raises ColdStorageWriteError on failure so the caller
    can abort without dropping the partition.
    """

    class ColdStorageWriteError(RuntimeError):
        """Raised when the Cold Storage upload fails."""

    def __init__(self, backend_uri: str) -> None:
        self._backend_uri = backend_uri

    def upload(self, filename: str, data: BinaryIO) -> str:
        """Upload compressed data to Cold Storage.

        Args:
            filename: Target filename (e.g. 'audit_2024_01.json.gz').
            data: Readable binary stream of gzip-compressed bytes. The
                payload is consumed incrementally, so a multi-year archive
                is never materialised in memory as one blob (H-01/H-106).

        Returns:
            Location string confirming the upload (e.g. full S3 URI).

        Raises:
            ColdStorageWriteError: On any upload failure.
        """
        uri = self._backend_uri

        if uri.startswith("s3://"):
            return self._upload_s3(uri, filename, data)
        elif uri.startswith("file://"):
            return self._upload_file(uri, filename, data)
        else:
            raise self.ColdStorageWriteError(
                f"Unsupported Cold Storage backend URI: {uri!r}. "
                "Expected 's3://' or 'file://' prefix."
            )

    def _upload_s3(self, uri: str, filename: str, data: BinaryIO) -> str:
        """Upload to S3-compatible storage via boto3.

        ``Body`` accepts a readable binary stream, so boto3 streams the
        archive instead of requiring the caller to hold it in memory.
        """
        try:
            import boto3  # type: ignore[import]
        except ImportError as exc:
            raise self.ColdStorageWriteError(
                "boto3 is required for S3 cold storage. Install it with: pip install boto3"
            ) from exc

        bucket = uri[len("s3://"):]
        s3 = boto3.client("s3")
        key = filename
        try:
            s3.put_object(Bucket=bucket, Key=key, Body=data, ContentEncoding="gzip")
        except Exception as exc:
            raise self.ColdStorageWriteError(
                f"S3 upload failed for {filename}: {exc}"
            ) from exc

        location = f"{uri}/{key}"
        logger.info("ColdStorageAdapter: uploaded %s to %s", filename, location)
        return location

    def _upload_file(self, uri: str, filename: str, data: BinaryIO) -> str:
        """Write to local filesystem (dev/test backend), atomically.

        The stream is copied into a sibling temporary file which is fsynced
        and only then renamed onto the target path. A crash mid-copy leaves
        the target absent (or its previous complete content) instead of a
        truncated archive that the caller would confirm as a successful
        export (H-03).
        """
        base_path = uri[len("file://"):]
        os.makedirs(base_path, exist_ok=True)
        target = os.path.join(base_path, filename)
        tmp_path: str | None = None
        try:
            fd, tmp_path = tempfile.mkstemp(
                dir=base_path, prefix=f".{filename}.", suffix=".tmp"
            )
            with os.fdopen(fd, "wb") as fh:
                shutil.copyfileobj(data, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
        except OSError as exc:
            raise self.ColdStorageWriteError(
                f"Filesystem write failed for {target}: {exc}"
            ) from exc
        finally:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_path)

        location = f"file://{target}"
        logger.info("ColdStorageAdapter: wrote %s to %s", filename, location)
        return location


# ---------------------------------------------------------------------------
# ExportOrchestrator
# ---------------------------------------------------------------------------


class ExportOrchestrator:
    """Orchestrates the read → compress → upload pipeline for one archive period.

    REQ-L3-AL003-002: uploads FIRST, drops partition ONLY after confirmed success.
    REQ-L3-AL003-003: output is gzip-compressed JSON-Lines with all 9 mandatory fields.
    """

    _REQUIRED_EXPORT_FIELDS = [
        "actor", "actor_type", "op", "entity_type", "entity_id",
        "timestamp", "entity_version", "tenant_id", "source",
    ]

    #: In-memory budget of the archive spool. Anything beyond this rolls
    #: over to a temporary file on disk, so a multi-year export is bounded
    #: in RAM regardless of its total size (H-01/H-106).
    _SPOOL_MAX_MEMORY = 8 * 1024 * 1024

    def __init__(self, adapter: ColdStorageAdapter) -> None:
        self._adapter = adapter

    def export(
        self,
        cutoff_timestamp: datetime,
        year: int,
        month: int,
    ) -> ArchiveJobLog:
        """Export entries older than cutoff to Cold Storage.

        Args:
            cutoff_timestamp: Upper bound (exclusive) for entry timestamps.
            year: Year label for the archive filename.
            month: Month label for the archive filename.

        Returns:
            ArchiveJobLog with outcome and location.
        """
        filename = f"audit_{year:04d}_{month:02d}.json.gz"
        job_log = ArchiveJobLog(partition=filename)

        try:
            stream, count = self._build_archive(cutoff_timestamp)
        except Exception as exc:  # noqa: BLE001 — failure outcome captured + logged
            job_log.outcome = "failure"
            job_log.error_details = str(exc)
            logger.error(
                "ExportOrchestrator: failed to build archive %s: %s", filename, exc
            )
            return job_log

        if count == 0:
            stream.close()
            job_log.outcome = "skipped"
            job_log.entry_count = 0
            logger.info("ExportOrchestrator: no entries to archive for %s", filename)
            return job_log

        try:
            location = self._adapter.upload(filename, stream)
        except ColdStorageAdapter.ColdStorageWriteError as exc:
            job_log.outcome = "failure"
            job_log.error_details = str(exc)
            logger.error(
                "ExportOrchestrator: Cold Storage upload failed for %s: %s", filename, exc
            )
            return job_log
        finally:
            stream.close()

        job_log.entry_count = count
        job_log.cold_storage_location = location
        job_log.outcome = "success"
        logger.info(
            "ExportOrchestrator: archived %d entries to %s", count, location
        )
        return job_log

    def _build_archive(self, cutoff: datetime) -> tuple[BinaryIO, int]:
        """Stream entries and compress into gzip JSON-Lines.

        REQ-L3-AL003-003: each line has all 9 mandatory fields plus the
        entry identity and structured details. No secrets.

        The compressed output is written to a ``SpooledTemporaryFile``:
        the first ``_SPOOL_MAX_MEMORY`` bytes stay in RAM, anything beyond
        rolls over to disk. The archive as a whole is therefore never
        buffered in memory (H-01/H-106).

        Returns:
            Tuple of (readable binary stream positioned at 0, entry_count).
            The caller owns the stream and must close it.
        """
        buf = tempfile.SpooledTemporaryFile(
            max_size=self._SPOOL_MAX_MEMORY, mode="w+b"
        )
        count = 0

        try:
            with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
                for entry in AuditLogQuery.get_entries_before(cutoff):
                    record = self._serialize_entry(entry)
                    line = json.dumps(record, default=str) + "\n"
                    gz.write(line.encode("utf-8"))
                    count += 1
            buf.seek(0)
        except BaseException:
            buf.close()
            raise

        return buf, count

    @staticmethod
    def _serialize_entry(entry: AuditEntry) -> dict[str, Any]:
        """Convert an AuditEntry to the required export dict.

        REQ-L3-AL003-003: all 9 mandatory fields present. api_key_hash is
        the already-hashed value (never raw key).

        ``id`` (the entry's own identity) and ``details`` (the structured
        operation payload) are carried as well, so an archived line stays
        a complete record of the entry after the source rows are purged
        (H-02).
        """
        return {
            "id": str(entry.id),
            "actor": entry.actor,
            "actor_type": entry.actor_type,
            "op": entry.op,
            "entity_type": entry.entity_type,
            "entity_id": str(entry.entity_id),
            "timestamp": entry.timestamp.isoformat() if entry.timestamp else None,
            "entity_version": entry.entity_version,
            "tenant_id": str(entry.tenant_id),
            "source": entry.source,
            "client_name": entry.client_name,
            # api_key_hash is already hashed; include for audit trail completeness.
            # The raw key is never stored in AuditEntry (REQ-L2-AL-002).
            "api_key_hash": entry.api_key_hash,
            "change_reason": entry.change_reason,
            "details": entry.details,
        }


# ---------------------------------------------------------------------------
# PartitionDropper — ADR-L3-AL003-02
# ---------------------------------------------------------------------------


class PartitionDropper:
    """Removes expired audit entries after a confirmed export (ADR-L3-AL003-02).

    REQ-L3-AL003-002: called ONLY after ExportOrchestrator.export() returns
    outcome='success'. Never called on failure.

    ``AuditEntry`` is not natively PostgreSQL-partitioned in v1, so there is no
    ``DETACH/DROP PARTITION`` to issue. A raw ``DELETE`` is not a substitute:
    the mandatory BEFORE DELETE append-only trigger (audit/migrations/0002)
    rejects it, so the old implementation failed on the first row and the same
    rows were re-exported every month (S0.3-A / L0-001).

    Deletion instead goes through the narrow SECURITY DEFINER maintenance
    function installed by audit/migrations/0020. It disables only
    ``trg_audit_entry_append_only`` for the duration of one transaction, deletes
    rows older than the cutoff, and re-enables the trigger even on error. Its
    EXECUTE privilege is granted exclusively to the archiver role.
    ``session_replication_role`` is deliberately never used — that would also
    disable FK triggers and every other user trigger on the table.

    Lock window / cutoff bound (DBE-03, DBE-05): ``DISABLE TRIGGER`` holds
    ACCESS EXCLUSIVE on ``audit_entry`` until the calling transaction commits.
    The function deletes in bounded batches (summing per-batch ``ROW_COUNT``),
    which limits each statement's duration and WAL footprint but does **not**
    shorten that table-lock window — the whole loop runs under one lock. Keep
    the cutoff narrow (this is the monthly, multi-year retention job). The
    definer rejects any cutoff more recent than 30 days, so the elevated
    arbitrary-cutoff capability inherited by the app role via the cluster-wide
    ``archiver`` membership cannot erase recent audit history.
    """

    #: Bounded maintenance call — the only supported way to purge audit rows.
    _PURGE_SQL = "SELECT audit_ops.purge_entries_before(%s)"

    @staticmethod
    def drop_partition(cutoff_timestamp: datetime) -> int:
        """Delete entries older than the cutoff via the maintenance function.

        Idempotent: a second call deletes nothing and returns 0. The append-only
        trigger is left present and enabled in both the success and error paths.

        Args:
            cutoff_timestamp: Delete entries with timestamp < cutoff.

        Returns:
            Number of rows deleted.
        """
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute(PartitionDropper._PURGE_SQL, [cutoff_timestamp])
            deleted = cursor.fetchone()[0]

        logger.info(
            "PartitionDropper: deleted %d entries older than %s from primary DB.",
            deleted,
            cutoff_timestamp,
        )
        return deleted


# ---------------------------------------------------------------------------
# ArchiveLifecycleManager — COMP-AL-003 main entry point
# ---------------------------------------------------------------------------


class ArchiveLifecycleManager:
    """Celery-Beat task entry point for monthly audit log archiving.

    REQ-L3-AL003-001: scheduled monthly via Celery-Beat (see celery.py for
    CELERY_BEAT_SCHEDULE configuration).

    REQ-L3-AL003-002: Fail-Safe protocol —
        1. Export entries to Cold Storage via ExportOrchestrator
        2. Receive confirmation (outcome='success')
        3. Only then drop the partition via PartitionDropper

    REQ-L3-AL003-003: archive format is gzip JSON-Lines with all mandatory fields.
    """

    def __init__(
        self,
        orchestrator: ExportOrchestrator | None = None,
        dropper: PartitionDropper | None = None,
    ) -> None:
        backend_uri = _get_cold_storage_backend()
        if orchestrator is None and backend_uri:
            adapter = ColdStorageAdapter(backend_uri)
            orchestrator = ExportOrchestrator(adapter)
        self._orchestrator = orchestrator
        self._dropper = dropper or PartitionDropper()

    def run_monthly_archive(self) -> list[ArchiveJobLog]:
        """Execute the monthly archive job.

        Determines the cutoff timestamp (now - retention_years), exports all
        matching entries partition by partition, and drops each partition after
        confirmed export.

        Returns:
            List of ArchiveJobLog instances (one per processed month partition).
        """
        if self._orchestrator is None:
            logger.warning(
                "ArchiveLifecycleManager: AUDIT_COLD_STORAGE_BACKEND is not configured. "
                "Skipping archive job."
            )
            return []

        retention_years = _get_retention_years()
        now = datetime.now(tz=UTC)
        # Cutoff: entries older than retention_years years
        cutoff = now - timedelta(days=365 * retention_years)

        logger.info(
            "ArchiveLifecycleManager: starting monthly archive. cutoff=%s retention=%dy",
            cutoff.isoformat(),
            retention_years,
        )

        logs: list[ArchiveJobLog] = []
        job_log = self._orchestrator.export(
            cutoff_timestamp=cutoff,
            year=cutoff.year,
            month=cutoff.month,
        )
        logs.append(job_log)

        if job_log.outcome == "success":
            self._dropper.drop_partition(cutoff_timestamp=cutoff)
        elif job_log.outcome == "failure":
            logger.error(
                "ArchiveLifecycleManager: export failed (%s). "
                "Partition NOT dropped (fail-safe). Error: %s",
                job_log.partition,
                job_log.error_details,
            )

        return logs


# ---------------------------------------------------------------------------
# Celery task registration
# ---------------------------------------------------------------------------

try:
    from celery import shared_task  # type: ignore[import]

    @shared_task(name="audit.archive_lifecycle_manager")
    def run_monthly_archive_task() -> None:
        """Celery-Beat task for monthly audit log archiving.

        REQ-L3-AL003-001: scheduled at 00:00 on the 1st of each month.
        Configure in CELERY_BEAT_SCHEDULE:
            'audit-monthly-archive': {
                'task': 'audit.archive_lifecycle_manager',
                'schedule': crontab(hour=0, minute=0, day_of_month=1),
            }
        """
        manager = ArchiveLifecycleManager()
        logs = manager.run_monthly_archive()
        for log in logs:
            logger.info(
                "ArchiveTask: job_id=%s partition=%s outcome=%s entries=%d location=%s",
                log.job_id,
                log.partition,
                log.outcome,
                log.entry_count,
                log.cold_storage_location,
            )

except ImportError:
    # Celery not installed — task registration is skipped.
    # ArchiveLifecycleManager can still be instantiated and called manually.
    logger.debug(
        "audit.archive: celery not installed; Celery task registration skipped."
    )


__all__ = [
    "ArchiveJobLog",
    "ArchiveLifecycleManager",
    "ColdStorageAdapter",
    "ExportOrchestrator",
    "PartitionDropper",
]
