"""Backfill missing pgvector embeddings for Requirement, TraceLink, Icd and Memory (#794, #2211).

Embeddings are written opportunistically, on create/update only
(``RequirementService._generate_and_store_embedding`` for the lazy read path,
``application.embedding_dispatch`` + ``application.tasks.embed_rows_task`` for
the write paths — #1401). There has never been a
path that fills them for rows that already exist — which is why fixing the
dimension mismatch in #794 is necessary but not sufficient: without a
backfill, a deployment's entire existing corpus stays permanently
un-embedded and ``artifact.search``'s semantic pass keeps returning nothing
for it. This command is that missing path.

Usage::

    python manage.py backfill_embeddings              # every tenant, all models
    python manage.py backfill_embeddings --dry-run    # count only, no writes
    python manage.py backfill_embeddings --model requirement --tenant <uuid>
    python manage.py backfill_embeddings --model icd
    python manage.py backfill_embeddings --force      # also re-embed existing
                                                     # (re-stamps embedding_model)

ICDs became backfillable in Datenmodell-Konsolidierung Task 28c-2. Before it,
the embedding lived on ``IcdVersion``, whose rows are immutable (enforced by a
BEFORE UPDATE trigger), so a missing embedding could only ever be filled by
creating a *new contract revision* — this command could do nothing but report
the gap. The embedding now lives on the mutable ``Icd`` row, so the same
``.update(embedding=...)`` write the other two models use works for it, and a
generation that failed once is simply retried on the next run.

Idempotency and locking are unchanged by that move: like the other two models,
the write is a bare ``.update()`` of a single derived column, keyed on the row
id, with no version bump and no read-modify-write of any other field. It
therefore needs no row lock — a concurrent contract update racing this command
can only overwrite the vector with one generated from newer text, which is the
outcome you want either way.

Tenancy: iterates tenants explicitly and arms both the app-layer
``TenantContext`` and the DB-level ``app.current_tenant`` RLS variable via
``persistence.middleware.set_request_tenant`` for each. A management command
has no request/middleware around it, so without that the least-privilege
runtime role (``DB_APP_USER``) reads an empty table under RLS and the command
would report success having changed nothing.

Fails fast (``CommandError``) when the configured embedding provider's output
width does not match the column width, instead of silently skipping every
row — the exact silent-degradation shape #794 was about. It also exits
non-zero (``CommandError`` with the counter report) when rows failed to
embed during the run (#2518 H-32), so a cron job does not mistake a partial
backfill for success; rows are only written on success, so a re-run retries
exactly the failures.
"""
from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

_MODEL_CHOICES = ("requirement", "tracelink", "icd", "memory", "all")

#: Rows fetched (and updated) per DB round-trip. Since #2152 this also bounds
#: the provider calls: ``embed_rows`` hands the whole chunk to the embedding
#: model in ONE batched call, so a chunk is one inference batch instead of
#: ``batch_size`` single-row encodes. Memory stays bounded by the same number.
_DEFAULT_BATCH_SIZE = 200

#: Probe text for the up-front dimension check. Any non-empty string works;
#: every provider is deterministic in output *width* regardless of input.
_PROBE_TEXT = "embedding dimension probe"


class Command(BaseCommand):
    help = (
        "Generate missing Requirement/TraceLink/Icd/Memory embeddings for "
        "semantic search (#794, #2211)."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--model",
            choices=_MODEL_CHOICES,
            default="all",
            help="Which model to backfill (default: all).",
        )
        parser.add_argument(
            "--tenant",
            default=None,
            help="Restrict to a single tenant id (default: every active tenant).",
        )
        parser.add_argument(
            "--batch-size",
            type=int,
            default=_DEFAULT_BATCH_SIZE,
            help=f"Rows per DB round-trip (default: {_DEFAULT_BATCH_SIZE}).",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Stop after this many rows per model per tenant (smoke tests).",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help=(
                "Also regenerate embeddings for rows that already have one "
                "(re-stamps embedding_model with the model that produced the "
                "new vector)."
            ),
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would be embedded without writing anything.",
        )

    # -- orchestration ------------------------------------------------------

    def handle(self, *args, **options) -> None:
        from persistence.models import Tenant

        batch_size = max(1, int(options["batch_size"]))
        dry_run = bool(options["dry_run"])
        force = bool(options["force"])
        limit: int | None = options["limit"]
        models = (
            ("requirement", "tracelink", "icd", "memory")
            if options["model"] == "all"
            else (options["model"],)
        )

        provider_dimensions = self._verify_provider_dimensions(models)

        tenants = Tenant.objects.all().order_by("slug")
        if options["tenant"]:
            try:
                tenant_uuid = UUID(str(options["tenant"]))
            except ValueError as error:
                raise CommandError(f"Invalid tenant id {options['tenant']}.") from error
            tenants = tenants.filter(id=tenant_uuid)
            if not tenants.exists():
                raise CommandError(f"No tenant with id {options['tenant']}.")

        self.stdout.write(
            f"Embedding provider produces {provider_dimensions}-dim vectors; "
            f"backfilling {', '.join(models)} across {tenants.count()} tenant(s)"
            + (" [DRY RUN]" if dry_run else "")
        )

        totals = {"embedded": 0, "skipped_empty": 0, "failed": 0}
        for tenant in tenants:
            self._backfill_tenant(
                tenant=tenant,
                models=models,
                batch_size=batch_size,
                limit=limit,
                force=force,
                dry_run=dry_run,
                totals=totals,
            )

        summary = "embedded={embedded} skipped_empty={skipped_empty} failed={failed}".format(
            **totals
        )
        # H-32 (#2518): a run with failed rows must not exit 0 -- cron/CI
        # otherwise treats a partially failed backfill as success and the gap
        # is never retried. CommandError exits non-zero while keeping the full
        # counter report in the message; rows are only written on success, so
        # a re-run retries exactly the failures.
        if totals["failed"]:
            raise CommandError(
                f"Backfill finished with {totals['failed']} embedding failure(s): "
                f"{summary}. Re-run the command to retry them."
            )
        self.stdout.write(self.style.SUCCESS(f"Done. {summary}"))

    def _verify_provider_dimensions(self, models: Iterable[str]) -> int:
        """Abort before touching any row when provider and columns disagree.

        This is the whole point of #794: the previous behaviour was to skip
        every single write and log it at DEBUG, so an operator saw a
        successful-looking run and an empty semantic search.
        """
        from llm_adapter.embedding_service import generate_embedding

        probe = generate_embedding(_PROBE_TEXT)
        if probe is None:
            raise CommandError(
                "The configured embedding provider returned no vector. Check "
                "EMBEDDING_PROVIDER / provider connectivity, then re-run "
                "(`manage.py check` reports known misconfigurations)."
            )

        for name in models:
            model = self._resolve_model(name)
            column_dimensions = model._meta.get_field("embedding").dimensions
            if len(probe) != column_dimensions:
                raise CommandError(
                    f"Dimension mismatch: provider produces {len(probe)}-dim "
                    f"vectors but {model.__name__}.embedding is "
                    f"vector({column_dimensions}). Nothing was written. Either "
                    f"use a provider of matching width, or set the "
                    f"EMBEDDING_VECTOR_DIMENSIONS environment variable to "
                    f"{len(probe)}, run `manage.py makemigrations` + `manage.py "
                    f"migrate`, then re-run this command (#794, #826)."
                )
        return len(probe)

    @staticmethod
    def _resolve_model(name: str):
        """Return the Django model for a ``--model`` choice.

        Delegates to ``application.embedding_backfill`` (Plan G G1.2) so the
        command and the after-commit embedding task resolve the same model set
        from one place.
        """
        from application.embedding_backfill import resolve_embedding_model

        return resolve_embedding_model(name)

    # -- per-tenant work ----------------------------------------------------

    def _backfill_tenant(
        self,
        *,
        tenant,
        models: Iterable[str],
        batch_size: int,
        limit: int | None,
        force: bool,
        dry_run: bool,
        totals: dict,
    ) -> None:
        from persistence.middleware import clear_request_tenant, set_request_tenant

        set_request_tenant(tenant.id)
        try:
            for name in models:
                self._backfill_model(
                    tenant=tenant,
                    name=name,
                    batch_size=batch_size,
                    limit=limit,
                    force=force,
                    dry_run=dry_run,
                    totals=totals,
                )
        finally:
            # Paired unconditionally: an unpaired set_request_tenant would
            # leave app.current_tenant armed on this connection for whatever
            # runs next on it (see persistence.middleware's own note).
            clear_request_tenant()

    def _backfill_model(
        self,
        *,
        tenant,
        name: str,
        batch_size: int,
        limit: int | None,
        force: bool,
        dry_run: bool,
        totals: dict,
    ) -> None:
        model = self._resolve_model(name)
        queryset = model.objects.all().order_by("id")
        if not force:
            queryset = queryset.filter(embedding__isnull=True)
        # The vector column is never read here, only written. Deferring it
        # keeps a --force run from dragging every existing vector back through
        # the ORM (the #571 shape).
        queryset = queryset.defer("embedding")

        pending = list(queryset.values_list("id", flat=True)[: limit or None])
        if not pending:
            return

        self.stdout.write(
            f"  {tenant.slug}/{model.__name__}: {len(pending)} row(s) to embed"
        )
        if dry_run:
            return

        for start in range(0, len(pending), batch_size):
            self._embed_batch(
                name=name,
                ids=pending[start : start + batch_size],
                totals=totals,
            )

    def _embed_batch(self, *, name: str, ids: list[UUID], totals: dict) -> None:
        """Embed one batch by delegating to the shared row-level helper.

        Plan G G1.2: the row loop lives in ``application.embedding_backfill`` so
        this command and the ReqIF importer's after-commit task cannot drift
        apart. Only the orchestration stays here — tenant iteration, the
        pending-id query, batching and the report.
        """
        from application.embedding_backfill import embed_rows

        embed_rows(name, ids, totals=totals)

