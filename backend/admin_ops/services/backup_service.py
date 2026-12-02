"""
admin_ops — BackupService (REQ-L1-046).

Stateless service that owns the lifecycle of a :class:`BackupMetadata`
row from creation through deletion. All public methods are admin-only
and produce a corresponding AuditLog entry via ``ServiceBase._audit``.

The actual data extraction is delegated to ``django.core.management``.
This keeps the file format deterministic (``dumpdata`` -> JSON) and
reversible (``loaddata`` from :class:`AdminRestoreService`).
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import logging
import os
import time
import uuid
from datetime import UTC, datetime
from uuid import UUID

from django.core.management import call_command
from django.db import transaction

from admin_ops.models import BackupMetadata, BackupStatus, BackupType
from admin_ops.services.admin_restore_service import DEFAULT_BACKUP_FORMAT_VERSION
from admin_ops.services.exceptions import BackupNotFoundError, BackupStorageError
from admin_ops.services.paths import absolute_backup_path, backup_root
from application.base import ServiceBase
from auth_tenancy.context import AuthContext

logger = logging.getLogger(__name__)


# Maximum number of backups returned by list_backups() in one call. Hard cap
# to prevent an operator from pulling a multi-thousand-row page by accident.
_LIST_LIMIT_CAP = 1000


def _elapsed_ms(started_at: float) -> float:
    """Milliseconds elapsed since a :func:`time.perf_counter` reading."""
    return (time.perf_counter() - started_at) * 1000.0


def _discard_file(path: str) -> None:
    """Remove *path* if it exists; used to clean up a rolled-back backup."""
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


class _HashingWriter:
    """Binary sink that hashes and counts the bytes it forwards (#2175).

    Sits between :class:`gzip.GzipFile` and the temp file, so the SHA-256 of the
    stored (compressed) bytes is computed while they are written instead of in
    a second full-payload pass over the whole backup.
    """

    def __init__(self, raw, hasher: "hashlib._Hash") -> None:
        self._raw = raw
        self._hasher = hasher
        self.bytes_written = 0
        self.closed = False

    def write(self, data: bytes) -> int:
        self._hasher.update(data)
        self._raw.write(data)
        self.bytes_written += len(data)
        return len(data)

    def flush(self) -> None:
        self._raw.flush()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self._raw.flush()
        finally:
            self._raw.close()


class _StreamingDump:
    """Gzip-compress a ``dumpdata`` stream to *path* with bounded memory.

    Issue #2175: the whole dump used to live in an ``io.StringIO``, then again
    as a ``gzip.compress`` copy, then again for the SHA-256 pass — several
    times the dataset size resident at once inside one cgroup. This writes the
    UTF-8 JSON straight through gzip to disk (``write_through``), hashing the
    compressed bytes as they go, so peak memory is a fixed buffer rather than
    the dump.

    The gzip header is deterministic (``mtime=0``, empty filename), matching
    the previous ``gzip.compress(..., mtime=0)`` contract.
    """

    def __init__(self, path: str) -> None:
        self.path = path
        self._hasher = hashlib.sha256()
        self._raw = open(path, "wb")
        self._sink = _HashingWriter(self._raw, self._hasher)
        self._gz = gzip.GzipFile(
            fileobj=self._sink, mode="wb", mtime=0, filename=""
        )
        # ``write_through`` keeps the text layer from buffering the whole
        # stream; every write reaches gzip immediately.
        self.text = io.TextIOWrapper(
            self._gz, encoding="utf-8", newline="", write_through=True
        )
        self.digest = ""
        self.size = 0
        self._stream_closed = False

    def close_stream(self) -> None:
        """Flush and close the gzip stream so its footer is written."""
        if self._stream_closed:
            return
        self.text.flush()
        # Closing the wrapper closes the GzipFile (writing the footer) but not
        # the sink, which owns the file descriptor.
        self.text.close()
        self._sink.close()
        self._stream_closed = True
        self.size = self._sink.bytes_written

    def finalise_digest(self) -> str:
        """Return the SHA-256 of the stored bytes (requires close_stream)."""
        if not self._stream_closed:
            self.close_stream()
        self.digest = self._hasher.hexdigest()
        return self.digest

    def abort(self) -> None:
        """Close whatever is open and delete the partial temp file."""
        if not self._stream_closed:
            try:
                self.text.close()
            except OSError:
                pass
            try:
                self._sink.close()
            except OSError:
                pass
            self._stream_closed = True
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass


class _PhaseTimer:
    """Collect the wall-clock span of each ``create_backup`` phase (#2151).

    Observability only: the timer never influences control flow, never
    touches the transaction boundary and never looks at the payload. It
    exists so a 44 s synchronous backup reports *where* the time went
    instead of leaving one opaque access-log line.

    Each :meth:`start` closes the span that was running, so phases never
    overlap and the rendered ``total`` is an upper bound of every single
    phase. An open span is closed when the snapshot is rendered — which
    is exactly what the failure path needs: the phase that blew up is
    reported with the time it ran before raising.
    """

    def __init__(self) -> None:
        self._started_at = time.perf_counter()
        self._phases: dict[str, float] = {}
        self._label: str | None = None
        self._label_started = self._started_at

    def start(self, label: str) -> None:
        """Close the running span (if any) and open ``label``."""
        self._close()
        self._label = label
        self._label_started = time.perf_counter()

    def stop(self) -> None:
        """Close the running span without opening a new one."""
        self._close()

    def _close(self) -> None:
        if self._label is not None:
            self._phases[self._label] = _elapsed_ms(self._label_started)
            self._label = None

    def phases_json(self) -> str:
        """Render ``{"<phase>": ms, ..., "total": ms}`` as compact JSON.

        ``total`` is the full ``create_backup`` wall clock, so it also
        covers the row insert and the audit write that have no phase of
        their own. Safe to call more than once.
        """
        self._close()
        phases = dict(self._phases)
        # Guard: ``total`` is measured after every phase, so it is already
        # the larger value; clamping keeps that invariant visible in the
        # log even after the sub-millisecond rounding below.
        phases["total"] = max(
            _elapsed_ms(self._started_at),
            max(phases.values(), default=0.0),
        )
        return json.dumps(
            {name: round(value, 3) for name, value in phases.items()},
            separators=(",", ":"),
        )


class BackupService:
    """Admin-only service that creates / lists / gets / deletes backups.

    Stateless. The service holds no per-request state; the only persistent
    artefact is the :class:`BackupMetadata` row.

    Public API (see ``backend/admin_ops/services/INTERFACES.md`` §2.1):

    * :meth:`create_backup` — create a row + write the data file.
    * :meth:`list_backups` — admin overview listing.
    * :meth:`get_backup`   — single row lookup.
    * :meth:`delete_backup`— remove the row (and the file on disk).
    """

    # -- Write: create ---------------------------------------------------

    def create_backup(
        self,
        ctx: AuthContext,
        *,
        backup_type: str = BackupType.FULL,
        metadata: dict | None = None,
    ) -> BackupMetadata:
        """Create a new backup and persist its row (admin-only).

        The method runs the full ``create_backup`` workflow inside a
        single :func:`django.db.transaction.atomic` block:

        1. Gate the caller (admin role).
        2. Validate the ``backup_type`` argument.
        3. Insert a ``pending`` row.
        4. Stream ``dumpdata`` through gzip to a temp file, computing SHA-256
           and size as the bytes are written (#2175: bounded memory).
        5. Publish the file at ``MEDIA_ROOT/backups/<id>.json.gz``.
        6. Update the row to ``completed`` with checksum + size.
        7. Emit the ``backup.create`` audit entry.

        Any failure inside steps 4-6 rolls back the row. A *second*
        small atomic block then marks the row as ``failed`` with the
        captured exception so the operator can see what happened; if
        that block also fails, the original exception is re-raised and
        the row is left ``pending`` (best-effort failure accounting).

        Issue #2151: the duration of each step is logged as
        ``phases_ms={...}`` on the success line and — with the phase that
        raised included — on the failure path. Timing is observational
        only; it changes neither the workflow nor the transaction.
        """
        ServiceBase._assert_permission(ctx, "admin")
        ServiceBase._set_tenant_context(ctx)

        if backup_type not in BackupType.values:
            raise ValueError(
                f"Unknown backup_type {backup_type!r}; expected one of "
                f"{list(BackupType.values)}."
            )

        summary_metadata = dict(metadata or {})
        backup_id = uuid.uuid4()
        # Issue #823: the dump is written gzip-compressed (a plain dumpdata of
        # the full instance is several hundred KB of highly repetitive JSON).
        # Django's ``loaddata`` reads compressed fixtures transparently, so the
        # restore path is unchanged — only the on-disk suffix and the
        # checksum/size (which now describe the bytes actually stored) differ.
        target_path = os.path.join(
            backup_root(), f"{backup_id}.json.gz"
        )
        # Issue #2151: per-phase timings for the success and the failure
        # path. Purely observational — no phase is skipped, reordered or
        # moved out of the transaction below.
        phase_timer = _PhaseTimer()

        try:
            with transaction.atomic():
                row = BackupMetadata.objects.create(
                    id=backup_id,
                    status=BackupStatus.PENDING,
                    backup_type=backup_type,
                    metadata=summary_metadata,
                    created_by_id=ctx.user_id,
                )

                # 4. Stream dumpdata through gzip into a temp file (#2175).
                # The previous implementation held the full JSON in a
                # StringIO, a second full gzip.compress copy and a third pass
                # for the checksum — several multiples of the dump resident at
                # once. Streaming keeps peak memory at a buffer and hashes the
                # stored bytes during the write. ``mtime=0`` keeps the gzip
                # header deterministic for a given payload.
                os.makedirs(backup_root(), exist_ok=True)
                temp_path = f"{target_path}.{uuid.uuid4().hex}.tmp"
                # The gzip phase opens the deterministic stream (and, on
                # failure, reports the setup cost before raising).
                phase_timer.start("gzip")
                try:
                    stream = _StreamingDump(temp_path)
                except Exception:
                    _discard_file(temp_path)
                    raise
                try:
                    phase_timer.start("dumpdata")
                    call_command("dumpdata", stdout=stream.text, format="json")

                    # The "gzip" phase closes the stream (its footer) and the
                    # "sha256" phase reads the digest accumulated during the
                    # write — both bounded, neither copies the payload.
                    phase_timer.start("gzip")
                    stream.close_stream()

                    phase_timer.start("sha256")
                    digest = stream.finalise_digest()
                    size = stream.size

                    # 5. Publish the file. We do this inside the same
                    # transaction so a write failure rolls back the row.
                    # The "persist" phase is the rename plus the row save.
                    phase_timer.start("persist")
                    os.replace(temp_path, target_path)
                except Exception:
                    stream.abort()
                    raise

                # 6. Flip the row to completed.
                row.status = BackupStatus.COMPLETED
                row.file_path = os.path.relpath(target_path, backup_root())
                row.file_size_bytes = size
                row.checksum_sha256 = digest
                row.completed_at = datetime.now(UTC)
                row.modified_by_id = ctx.user_id
                # Stamp the summary metadata (counts only — we don't
                # double-store the data file's contents).
                summary_metadata.setdefault("file_size_bytes", size)
                summary_metadata.setdefault("checksum_sha256", digest)
                # P7/D17: a versioned format contract so a restore can refuse
                # an unknown layout instead of blindly replaying it. Forced
                # (not setdefault) — a caller cannot stamp an unsupported
                # version on a backup this service produced.
                summary_metadata["format_version"] = (
                    DEFAULT_BACKUP_FORMAT_VERSION
                )
                row.metadata = summary_metadata
                row.save()
                phase_timer.stop()

                # 7. Audit. The v1 audit writer ignores ``details``;
                # encode the operation_kind in ``change_reason`` so
                # operators can still grep the audit log for it.
                ServiceBase._audit(
                    ctx,
                    operation="create",
                    entity_type="BackupMetadata",
                    entity_id=row.id,
                    change_reason=(
                        f"backup.create backup_type={backup_type} "
                        f"file_size_bytes={size}"
                    ),
                    details={
                        "operation_kind": "backup.create",
                        "backup_type": backup_type,
                        "file_path": row.file_path,
                        "file_size_bytes": size,
                        "checksum_sha256": digest,
                    },
                )

                # The existing "created backup id=… size=…" prefix is kept
                # verbatim so existing log greps still match; the phase
                # breakdown is appended.
                logger.info(
                    "BackupService: created backup id=%s size=%d "
                    "phases_ms=%s",
                    row.id,
                    size,
                    phase_timer.phases_json(),
                )
                return row
        except OSError as exc:
            # GitHub #37: a filesystem error (typically PermissionError when
            # the backup directory is not writable) must not leak the raw OS
            # message ("Permission denied: /app/backups/") to REST/MCP
            # callers. Record the real cause for operators, but raise a
            # clean, actionable error for the caller.
            # The row is rolled back; a file published before the failure
            # would otherwise outlive it (#2175).
            _discard_file(target_path)
            self._record_failure(
                backup_id=backup_id,
                error=str(exc),
                backup_type=backup_type,
            )
            logger.error(
                "BackupService: backup directory %r is not writable: %s "
                "phases_ms=%s",
                backup_root(),
                exc,
                phase_timer.phases_json(),
            )
            raise BackupStorageError(
                "Backup storage is not writable. Configure the BACKUP_DIR "
                "environment variable to point at a writable directory, or "
                "check the permissions of the default backup path."
            ) from exc
        except Exception as exc:
            # The row is rolled back; remove any file already published so the
            # backup directory and the table cannot disagree (#2175).
            _discard_file(target_path)
            self._record_failure(
                backup_id=backup_id,
                error=str(exc),
                backup_type=backup_type,
            )
            # #2151: a backup that is slow and *then* fails is exactly the
            # case the phase split has to make diagnosable. The phase that
            # raised is included with the time it ran before failing.
            logger.warning(
                "BackupService: backup %s failed phases_ms=%s",
                backup_id,
                phase_timer.phases_json(),
            )
            raise

    # -- Read: list / get -------------------------------------------------

    def list_backups(
        self,
        ctx: AuthContext,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[BackupMetadata]:
        """Return backups ordered by ``-created_at`` (admin-only).

        The ``limit`` is capped to :data:`_LIST_LIMIT_CAP` rows; negative
        or non-integer inputs are coerced to safe defaults.
        """
        ServiceBase._assert_permission(ctx, "admin")
        ServiceBase._set_tenant_context(ctx)

        safe_limit = max(1, min(int(limit or 100), _LIST_LIMIT_CAP))
        safe_offset = max(0, int(offset or 0))

        # The table is instance-level; the ``objects`` manager is the
        # plain Django manager (no tenant filter). We use it directly.
        return list(
            BackupMetadata.objects.all()
            .order_by("-created_at")[safe_offset : safe_offset + safe_limit]
        )

    def get_backup(
        self, ctx: AuthContext, backup_id: UUID
    ) -> BackupMetadata:
        """Return a single backup row (admin-only).

        Raises :class:`BackupNotFoundError` if the row does not exist.
        """
        ServiceBase._assert_permission(ctx, "admin")
        ServiceBase._set_tenant_context(ctx)

        try:
            return BackupMetadata.objects.get(pk=backup_id)
        except BackupMetadata.DoesNotExist as exc:
            raise BackupNotFoundError(
                f"Backup {backup_id} not found."
            ) from exc

    # -- Write: delete ---------------------------------------------------

    def delete_backup(
        self, ctx: AuthContext, backup_id: UUID
    ) -> bool:
        """Delete a backup row and the file on disk (admin-only).

        Returns ``True`` if a row was removed, ``False`` if the id did
        not match anything. The audit row is only written on a real
        delete (idempotent no-op returns ``False`` without audit noise).
        """
        ServiceBase._assert_permission(ctx, "admin")
        ServiceBase._set_tenant_context(ctx)

        with transaction.atomic():
            row = (
                BackupMetadata.objects.filter(pk=backup_id).first()
            )
            if row is None:
                return False

            # Capture fields for the audit row before delete clears them.
            row_id = row.id
            row_path = row.file_path
            row_type = row.backup_type

            # Best-effort file removal — never let I/O block the DB delete.
            if row_path:
                abs_path = absolute_backup_path(row_path)
                try:
                    if os.path.isfile(abs_path):
                        os.remove(abs_path)
                except OSError as exc:
                    logger.warning(
                        "BackupService: could not remove file %s for "
                        "backup %s: %s",
                        abs_path,
                        row_id,
                        exc,
                    )

            row.delete()

            ServiceBase._audit(
                ctx,
                operation="delete",
                entity_type="BackupMetadata",
                entity_id=row_id,
                change_reason=f"backup.delete backup_type={row_type}",
                details={
                    "operation_kind": "backup.delete",
                    "backup_type": row_type,
                },
            )

            logger.info(
                "BackupService: deleted backup id=%s type=%s",
                row_id,
                row_type,
            )
            return True

    # -- Helpers ----------------------------------------------------------

    @staticmethod
    def _record_failure(
        *,
        backup_id: UUID,
        error: str,
        backup_type: str,
    ) -> None:
        """Best-effort: mark the failed row as ``status='failed'``.

        Runs in a separate atomic block so a rollback in the main flow
        has already cleared the row — we re-insert a ``failed`` marker
        keyed on the same id. Used by :meth:`create_backup` when the
        dumpdata / file write phase blows up.
        """
        try:
            with transaction.atomic():
                BackupMetadata.objects.create(
                    id=backup_id,
                    status=BackupStatus.FAILED,
                    backup_type=backup_type,
                    error_message=error[:8000],
                    completed_at=datetime.now(UTC),
                )
        except Exception:  # pragma: no cover - best-effort path
            logger.exception(
                "BackupService: failed to record failure for backup %s",
                backup_id,
            )


__all__ = ["BackupService"]
