"""``manage.py index_artifact_vectors`` -- backfill the Qdrant artifact vectors.

Usage::

    python manage.py index_artifact_vectors --tenant <uuid> --dry-run
    python manage.py index_artifact_vectors --tenant <uuid> --workspace <uuid>
    python manage.py index_artifact_vectors --type Requirement --type Icd
    python manage.py index_artifact_vectors --tenant <uuid> --checkpoint /tmp/vec.jsonl
    python manage.py index_artifact_vectors --tenant <uuid> --checkpoint /tmp/vec.jsonl --resume

Tenancy follows ``backfill_embeddings``: tenants are iterated explicitly and both
the app-layer ``TenantContext`` and the DB-level ``app.current_tenant`` RLS
variable are armed per tenant (cleared in ``finally``). No cross-tenant scan.

Output is JSON Lines, one object *per tenant*, each exactly::

    {"tenant": "...", "by_type": {"Requirement": {"upserted": N,
     "skipped": M, "failed": 0}}, "failures": {"<reason>": N}, "embed_calls": K,
     "duration_s": S, "written": N, "resumed": R, "pending": F,
     "status": "ok"|"partial", "failed_entities": [{"entity_type": "...",
     "entity_id": "...", "reason": "..."}]}

``--dry-run`` writes nothing to Qdrant (it does not even provision the
collection) and reports the embedding calls the real run would spend;
``upserted`` then counts the points that *would* be written. ``--recreate`` is
DESTRUCTIVE and never implicit: it deletes each in-scope ``..._artifacts_v2``
collection and its ``..._artifacts_live`` alias, losing every existing vector;
only the same run rebuilds them. It cannot be combined with ``--dry-run`` and
requires ``--tenant``, so its blast radius can never span tenants.

Partial-result contract (issue #2231)
-------------------------------------
A failed entity never discards the entities that were already written. Every
failure is counted per reason *and* listed by entity id in ``failed_entities``;
the run exits **2** (``CommandError(..., returncode=2)``) while any failure
remains, so a retry-after-success is visible to a wrapper -- exit 0 only ever
means "nothing is pending". ``embedding_unavailable`` stays a distinct failure
class (the provider answered with no vector) next to transport errors such as
``ResponseHandlingException``.

Retry and resume
----------------
``--retries`` bounds the retries per entity on transient failures (embedding
provider or Qdrant); the backoff is exponential with jitter, see
:func:`resilience.retry.retry_call`. 0 disables retrying.

``--checkpoint PATH`` records every entity that was successfully written (or
found unchanged) after each ``--batch-size`` entities. ``--resume`` loads that
file and skips the recorded ids, so an interrupted run continues with only the
open entities instead of re-walking the whole corpus. Without ``--resume`` an
existing checkpoint file is replaced by a fresh one. The checkpoint is scoped
to ``--workspace`` + ``--type``; a mismatching file is refused rather than
silently reused. (Independently of the checkpoint, an entity whose stored
``content_sha256``/``embedding_model`` is unchanged is already a cheap skip.)
"""
from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from application.artifact_indexer import (
    DEFAULT_INDEX_RETRIES,
    SOURCES,
    ArtifactIndexer,
    IndexerMetrics,
    recreate_artifact_collection,
    tenant_scope,
)
from application.artifact_vector_store import resolve_artifact_qdrant_config


_monotonic: Callable[[], float] = time.monotonic
_sleep: Callable[[float], None] = time.sleep

#: Bumped when the on-disk checkpoint shape changes incompatibly.
CHECKPOINT_VERSION = 1


class EmbedRateLimiter:
    """Embedding callable spacing calls to at most N per minute (<=0 disables).

    ``clock``/``sleep`` are injectable so a test can fake time.
    """

    def __init__(self, max_per_minute: int, *, clock: Callable[[], float] | None = None,
                 sleep: Callable[[float], None] | None = None) -> None:
        self._clock = clock or _monotonic
        self._sleep = sleep or _sleep
        self._interval = 60.0 / max_per_minute if max_per_minute > 0 else 0.0
        self._next: float | None = None

    def __call__(self, text: str) -> list[float] | None:
        if self._interval:
            now = self._clock()
            if self._next is not None and now < self._next:
                self._sleep(self._next - now)
                now = self._clock()
            self._next = now + self._interval
        import llm_adapter.embedding_service as embedding_service  # lazy, patchable

        return embedding_service.generate_embedding(text)


class IndexCheckpoint:
    """Resume checkpoint: the entity ids a run has already completed.

    One JSON file, rewritten atomically (``path.tmp`` + ``os.replace``) after
    every flush, so a killed process leaves either the previous or the new
    complete state -- never a truncated one. Tenants are keyed inside the file
    because one invocation may span tenants when ``--tenant`` is omitted.

    Only entities that were *written* or found *unchanged* are recorded; a
    failed entity stays open, which is exactly what ``--resume`` retries.
    """

    def __init__(self, path: str | os.PathLike[str], *, workspace_id: UUID | None,
                 entity_types: list[str]) -> None:
        self.path = Path(path)
        self._scope = {
            "workspace": str(workspace_id) if workspace_id is not None else None,
            "types": sorted(entity_types),
        }
        #: tenant id -> entity type -> completed entity ids
        self._done: dict[str, dict[str, set[str]]] = {}
        self._dirty = False

    def load(self) -> None:
        """Read an existing checkpoint, refusing a file written for another scope."""
        if not self.path.exists():
            raise CommandError(
                f"--resume needs an existing checkpoint; {self.path} does not exist."
            )
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CommandError(
                f"checkpoint {self.path} is unreadable: {exc}. Remove it or pass a new path."
            ) from exc
        if document.get("version") != CHECKPOINT_VERSION:
            raise CommandError(
                f"checkpoint {self.path} has version {document.get('version')!r}, "
                f"expected {CHECKPOINT_VERSION}. Remove it or pass a new path."
            )
        scope = document.get("scope") or {}
        if scope != self._scope:
            raise CommandError(
                f"checkpoint {self.path} was written for workspace="
                f"{scope.get('workspace')!r} types={scope.get('types')!r}, but this run "
                f"uses workspace={self._scope['workspace']!r} "
                f"types={self._scope['types']!r}. Pass a matching --checkpoint path "
                "or remove the file."
            )
        self._done = {
            str(tenant_id): {
                str(entity_type): {str(entity_id) for entity_id in entity_ids}
                for entity_type, entity_ids in by_type.items()
            }
            for tenant_id, by_type in (document.get("tenants") or {}).items()
        }

    def reset(self) -> None:
        """Start a fresh checkpoint (a run without ``--resume`` overwrites)."""
        self._done = {}
        self._dirty = True

    def done_for(self, tenant_id: UUID | str, entity_type: str) -> set[str]:
        return self._done.get(str(tenant_id), {}).get(entity_type, set())

    def mark(self, tenant_id: UUID | str, entity_type: str, entity_id: Any) -> None:
        by_type = self._done.setdefault(str(tenant_id), {})
        by_type.setdefault(entity_type, set()).add(str(entity_id))
        self._dirty = True

    def flush(self) -> None:
        """Write the checkpoint atomically; a no-op when nothing changed."""
        if not self._dirty:
            return
        document = {
            "version": CHECKPOINT_VERSION,
            "scope": self._scope,
            "tenants": {
                tenant_id: {
                    entity_type: sorted(entity_ids)
                    for entity_type, entity_ids in by_type.items()
                }
                for tenant_id, by_type in self._done.items()
            },
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.write_text(json.dumps(document, sort_keys=True), encoding="utf-8")
        os.replace(temporary, self.path)
        self._dirty = False


def _build_client(config: Any) -> Any:
    from qdrant_client import QdrantClient  # lazy: optional dependency

    return QdrantClient(url=config.base_url, api_key=config.api_key, timeout=config.timeout,
                        prefer_grpc=config.prefer_grpc)


def _parse_uuid_option(option: str, value: Any) -> UUID | None:
    """Parse a ``--tenant``/``--workspace`` value, as a ``CommandError``."""
    if not value:
        return None
    try:
        return UUID(str(value))
    except (AttributeError, TypeError, ValueError) as exc:
        raise CommandError(f"{option} must be a UUID, got {value!r}.") from exc


class Command(BaseCommand):
    help = (
        "Backfill the generic Qdrant artifact vectors (17 entity types incl. TraceLink). "
        "Writes are kept on partial failure: failed entity ids are reported and the run "
        "exits 2 until nothing is pending. --retries bounds transient-failure retries, "
        "--checkpoint/--resume make an interrupted run restartable. "
        "WARNING -- --recreate DESTROYS each in-scope '..._artifacts_v2' collection and its "
        "'..._artifacts_live' alias: every existing vector is lost and only this run rebuilds "
        "them. Runs against the configured Qdrant regardless of ARTIFACT_VECTOR_BACKEND."
    )

    #: Test seams: the real command builds a client and the indexer imports
    #: ``qdrant_client.models`` lazily.
    client_factory = staticmethod(_build_client)
    models_module: Any = None

    def add_arguments(self, parser) -> None:
        parser.add_argument("--tenant", default=None, help="Restrict to one tenant.")
        parser.add_argument("--workspace", default=None, help="Restrict to one workspace.")
        parser.add_argument("--type", action="append", dest="type", help=(
            f"Entity type (repeatable; default all): {', '.join(sorted(SOURCES))}."))
        parser.add_argument("--dry-run", action="store_true",
                            help="Write nothing; report embedding cost.")
        parser.add_argument("--batch-size", type=int, default=200, help=(
            "Rows per DB chunk and checkpoint flush interval."))
        parser.add_argument("--max-embeds-per-minute", type=int, default=120,
                            help="Embedding calls per minute; 0 disables throttling.")
        parser.add_argument("--retries", type=int, default=DEFAULT_INDEX_RETRIES, help=(
            "Retries per entity on a transient embedding/Qdrant failure, with "
            "exponential backoff + jitter; 0 disables retrying (default: %(default)s)."))
        parser.add_argument("--checkpoint", default=None, metavar="PATH", help=(
            "Record completed entity ids in PATH after every --batch-size entities so an "
            "interrupted run can be resumed. The file is scoped to --workspace/--type; "
            "without --resume an existing file is replaced."))
        parser.add_argument("--resume", action="store_true", help=(
            "Load --checkpoint PATH and skip the entity ids it records as done. "
            "Requires --checkpoint; the previous run's failures stay open."))
        parser.add_argument("--report", default=None, metavar="PATH", help=(
            "Also write the full machine-readable run report (per-tenant counters plus "
            "every failed entity id) as JSON to PATH."))
        parser.add_argument("--recreate", action="store_true", help=(
            "DESTRUCTIVE: delete the artifact collection + alias, re-index "
            "(requires --tenant)."))

    def handle(self, *args, **options) -> None:
        dry_run, recreate = bool(options["dry_run"]), bool(options["recreate"])
        resume = bool(options["resume"])
        checkpoint_path = options["checkpoint"]
        if dry_run and recreate:
            raise CommandError("--dry-run and --recreate are mutually exclusive.")
        if resume and not checkpoint_path:
            raise CommandError("--resume requires --checkpoint PATH.")
        if checkpoint_path and dry_run:
            raise CommandError(
                "--dry-run and --checkpoint are mutually exclusive: a dry run writes nothing "
                "and must never advance a resume checkpoint."
            )
        if checkpoint_path and recreate:
            raise CommandError(
                "--recreate and --checkpoint are mutually exclusive: the collections are "
                "dropped, so a checkpoint from before the rebuild would skip live entities."
            )
        entity_types: list[str] = options["type"] or list(SOURCES)
        unknown = [name for name in entity_types if name not in SOURCES]
        if unknown:
            raise CommandError(f"Unknown entity type(s): {', '.join(unknown)}.")

        tenant_id = _parse_uuid_option("--tenant", options["tenant"])
        workspace_id = _parse_uuid_option("--workspace", options["workspace"])
        if recreate and tenant_id is None:
            raise CommandError("--recreate requires --tenant: it must never span tenants.")

        config = resolve_artifact_qdrant_config()
        if not getattr(config, "base_url", "").strip():
            raise CommandError("No Qdrant base URL configured (QDRANT_BASE_URL).")
        client = self.client_factory(config)

        from persistence.models import Tenant

        tenants = Tenant.objects.all().order_by("slug")
        if tenant_id is not None:
            tenants = tenants.filter(id=tenant_id)
            if not tenants.exists():
                raise CommandError(f"No tenant with id {tenant_id}.")

        checkpoint = None
        if checkpoint_path:
            checkpoint = IndexCheckpoint(checkpoint_path, workspace_id=workspace_id,
                                         entity_types=entity_types)
            if resume:
                checkpoint.load()
            else:
                checkpoint.reset()
                checkpoint.flush()

        reports: list[dict[str, Any]] = []
        failed = 0
        for tenant in tenants:
            report = self._index_tenant(
                tenant, client, config, entity_types=entity_types,
                workspace_id=workspace_id,
                batch_size=_positive_int(options["batch_size"], 200),
                max_per_minute=int(options["max_embeds_per_minute"]),
                max_retries=max(0, int(options["retries"])),
                dry_run=dry_run, recreate=recreate, checkpoint=checkpoint,
            )
            reports.append(report)
            failed += report["pending"]

        self._write_report(options["report"], reports)
        if failed:
            raise CommandError(self._failure_message(failed, reports, options["report"]),
                               returncode=2)

    def _index_tenant(self, tenant, client, config, *, entity_types, workspace_id,
                      batch_size, max_per_minute, max_retries, dry_run, recreate,
                      checkpoint: IndexCheckpoint | None) -> dict[str, Any]:
        from persistence.middleware import clear_request_tenant, set_request_tenant

        started = _monotonic()
        by_type: dict[str, dict[str, int]] = {}
        failures: dict[str, int] = {}
        failed_entities: list[dict[str, str]] = []
        embed_calls = 0
        resumed = 0
        with tenant_scope(tenant.id):
            set_request_tenant(tenant.id)
            try:
                if recreate:
                    self._recreate(client, config, tenant.id, workspace_id)
                limiter = EmbedRateLimiter(max_per_minute)
                # One indexer per tenant: it caches the provisioned collections
                # (``_ensured``), so switching entity type must reset the metrics
                # only -- a fresh indexer would re-ensure the collection per type.
                indexer = ArtifactIndexer(
                    client, models_module=self.models_module, config=config,
                    embed_text=limiter, dry_run=dry_run, max_retries=max_retries,
                )
                for entity_type in entity_types:
                    metrics = IndexerMetrics()
                    indexer.metrics = metrics
                    done = (checkpoint.done_for(tenant.id, entity_type)
                            if checkpoint is not None else set())
                    pending_flush = 0
                    try:
                        for entity_id in self._entity_ids(entity_type, workspace_id,
                                                          batch_size):
                            if str(entity_id) in done:
                                resumed += 1
                                continue
                            outcome = indexer.index_entity(tenant.id, entity_type, entity_id)
                            if checkpoint is not None and outcome != "failed":
                                checkpoint.mark(tenant.id, entity_type, entity_id)
                            pending_flush += 1
                            if checkpoint is not None and pending_flush >= batch_size:
                                checkpoint.flush()
                                pending_flush = 0
                    finally:
                        # Keep the progress of an interrupted run: a KeyboardInterrupt
                        # or Qdrant failure below the per-entity retry must not throw
                        # away the ids that are already durable.
                        if checkpoint is not None:
                            checkpoint.flush()
                    by_type[entity_type] = {"upserted": metrics.upserted,
                                            "skipped": metrics.skipped,
                                            "failed": metrics.failed}
                    for reason, count in metrics.failures.items():
                        failures[reason] = failures.get(reason, 0) + count
                    failed_entities.extend(metrics.failed_entities)
                    embed_calls += metrics.would_embed if dry_run else metrics.embed_calls
            finally:
                clear_request_tenant()

        written = sum(counter["upserted"] for counter in by_type.values())
        pending = sum(counter["failed"] for counter in by_type.values())
        report = {
            "tenant": str(tenant.id),
            "by_type": by_type,
            "failures": failures,
            "embed_calls": embed_calls,
            "duration_s": round(_monotonic() - started, 3),
            "written": written,
            "resumed": resumed,
            "pending": pending,
            "status": "partial" if pending else "ok",
            "failed_entities": failed_entities,
        }
        self.stdout.write(json.dumps(report, sort_keys=True))
        return report

    def _write_report(self, path: str | None, reports: list[dict[str, Any]]) -> None:
        """Write the aggregate run report (``--report`` only)."""
        if not path:
            return
        totals = {
            key: sum(report[key] for report in reports)
            for key in ("written", "resumed", "pending")
        }
        totals["skipped"] = sum(
            counter["skipped"]
            for report in reports
            for counter in report["by_type"].values()
        )
        totals["embed_calls"] = sum(report["embed_calls"] for report in reports)
        document = {
            "generated_at": timezone.now().isoformat(),
            "status": "partial" if totals["pending"] else "ok",
            "totals": totals,
            "tenants": reports,
            "failed_entities": [
                {"tenant": report["tenant"], **entry}
                for report in reports
                for entry in report["failed_entities"]
            ],
        }
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(document, indent=2, sort_keys=True), encoding="utf-8")

    @staticmethod
    def _failure_message(failed: int, reports: list[dict[str, Any]],
                         report_path: str | None) -> str:
        written = sum(report["written"] for report in reports)
        resumed = sum(report["resumed"] for report in reports)
        where = (f"see {report_path}" if report_path
                 else "the per-tenant JSON line(s) above list the ids")
        hint = ("re-run with --resume and the same --checkpoint to retry only the open "
                "entities" if any(report["resumed"] for report in reports)
                else "re-run with --checkpoint/--resume to retry only the open entities")
        return (
            f"indexing failed for {failed} entities; {written} written, "
            f"{resumed} already complete from the checkpoint, {failed} pending -- "
            f"{where}. Written points were kept; {hint}."
        )

    @staticmethod
    def _entity_ids(entity_type: str, workspace_id: UUID | None,
                    batch_size: int) -> Iterator[UUID]:
        queryset = SOURCES[entity_type].model().objects.all().order_by("id")
        if workspace_id is not None:
            field = "source__workspace_id" if entity_type == "TraceLink" else "workspace_id"
            queryset = queryset.filter(**{field: workspace_id})
        return queryset.values_list("id", flat=True).iterator(chunk_size=batch_size)

    def _recreate(self, client, config, tenant_id: UUID, workspace_id: UUID | None) -> None:
        """Drop and re-provision the in-scope collections (``--recreate`` only).

        A ``--workspace`` filter that matches nothing is a ``CommandError``, not
        an empty success: ``--recreate`` is destructive, so an all-zero report
        with exit 0 would read as "rebuilt" when nothing was touched. ``--tenant``
        is validated the same way.
        """
        from persistence.models import Workspace

        workspaces = Workspace.objects.filter(tenant_id=tenant_id)
        if workspace_id is not None:
            workspaces = workspaces.filter(id=workspace_id)
            if not workspaces.exists():
                raise CommandError(f"No workspace {workspace_id} in tenant {tenant_id}.")
        for current in workspaces.iterator():
            recreate_artifact_collection(client, tenant_id, current.id, config=config,
                                         models_module=self.models_module)


def _positive_int(value: Any, default: int) -> int:
    """Coerce a CLI integer to at least 1, falling back to *default*."""
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return default
