"""``manage.py reconcile_artifact_index`` — completeness check + bounded repair.

Issue #2738. Two modes:

* **Repair (default):** scan the active external vector index against the
  canonical DB universe, backfill missing/drifted points through the existing
  :class:`~application.artifact_indexer.ArtifactIndexer` write path in bounded
  batches, and print the JSON run report. The run is lock-protected and
  idempotent; re-run until ``status == "complete"`` (or let the scheduled
  Celery task continue).

* **``--check``:** read-only exact completeness measurement. Exits 0 when the
  index is complete or the backend has no external index (pgvector), **2** when
  a concrete gap exists or the probe is unknown/unavailable — usable as a CI/
  deploy gate next to ``index_artifact_vectors``.

Examples::

    python manage.py reconcile_artifact_index --check
    python manage.py reconcile_artifact_index --tenant <uuid> --check --json
    python manage.py reconcile_artifact_index --workspace <uuid> --max-entities 1000
    python manage.py reconcile_artifact_index --dry-run --json
"""
from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from application.artifact_index_completeness import measure_completeness
from application.artifact_index_reconcile import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_MAX_ENTITIES,
    reconcile_index,
)


def _parse_uuid(option: str, value: str | None) -> UUID | None:
    if not value:
        return None
    try:
        return UUID(str(value))
    except (AttributeError, TypeError, ValueError) as exc:
        raise CommandError(f"{option} must be a UUID, got {value!r}.") from exc


class Command(BaseCommand):
    help = (
        "Check and repair artifact vector-index completeness (issue #2738): "
        "detect missing/drifted/orphan points, backfill in bounded batches, and "
        "report indexed/total, sparse readiness and the exact remaining gap. "
        "Read-only with --check. Backend-neutral; pgvector reports not-applicable."
    )

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--tenant", default=None, help="Restrict to one tenant.")
        parser.add_argument(
            "--workspace", default=None, help="Restrict to one workspace."
        )
        parser.add_argument(
            "--type",
            action="append",
            dest="entity_type",
            default=None,
            help="Entity type (repeatable; default all indexed types).",
        )
        parser.add_argument(
            "--check",
            action="store_true",
            help="Read-only exact completeness check; exit 2 on a gap/unknown.",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            dest="as_json",
            help="Print the full machine-readable JSON report.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report planned work without writing to Qdrant or embedding.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Ignore an existing reconcile lock for this scope.",
        )
        parser.add_argument(
            "--max-entities",
            type=int,
            default=DEFAULT_MAX_ENTITIES,
            help=(
                "Max entities processed by one repair run (default %(default)s; "
                "0 means scan/report only, a negative value removes the cap)."
            ),
        )
        parser.add_argument(
            "--batch-size",
            type=int,
            default=DEFAULT_BATCH_SIZE,
            help="DB/scroll chunk size (default %(default)s).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        tenant_id = _parse_uuid("--tenant", options["tenant"])
        workspace_id = _parse_uuid("--workspace", options["workspace"])
        entity_types = options.get("entity_type") or None
        as_json = bool(options["as_json"])
        check_only = bool(options["check"])

        if check_only and options["dry_run"]:
            raise CommandError("--check and --dry-run are mutually exclusive.")

        if check_only:
            report = measure_completeness(
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                entity_types=entity_types,
                exact=True,
            ).to_dict()
            self._emit(report, as_json=as_json, kind="completeness")
            if report.get("applicable") is False:
                # pgvector: no external index, the SLO is not applicable.
                return
            if report.get("complete") is not True:
                raise CommandError(
                    self._check_failure_message(report), returncode=2
                )
            return

        max_entities = options["max_entities"]
        if max_entities < 0:
            max_entities = None
        report = reconcile_index(
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            entity_types=entity_types,
            max_entities=max_entities,
            batch_size=max(1, int(options["batch_size"])),
            dry_run=bool(options["dry_run"]),
            force=bool(options["force"]),
        )
        self._emit(report, as_json=as_json, kind="reconcile")

        status = report.get("status")
        if status == "failed":
            raise CommandError(
                f"artifact index reconcile failed: {report.get('error')}",
                returncode=2,
            )
        if status == "partial":
            totals = report.get("totals", {})
            completeness = report.get("completeness") or {}
            raise CommandError(
                "artifact index reconcile is partial: "
                f"{totals.get('remaining', completeness.get('missing_count', '?'))} "
                "gap entities remain (budget reached or failures); re-run to "
                "continue. See the JSON report / --report-less output.",
                returncode=2,
            )
        # complete / dry_run / locked / unsupported all exit 0: locked means
        # another run owns the scope, unsupported is the pgvector default.

    def _emit(self, payload: dict[str, Any], *, as_json: bool, kind: str) -> None:
        if as_json:
            self.stdout.write(json.dumps(payload, sort_keys=True, default=str))
            return
        if kind == "completeness":
            self._emit_completeness_human(payload)
        else:
            self._emit_reconcile_human(payload)

    def _emit_completeness_human(self, report: dict[str, Any]) -> None:
        if report.get("applicable") is False:
            self.stdout.write(
                f"index completeness: not applicable for backend "
                f"{report.get('backend')!r} ({report.get('partial_reason')})."
            )
            return
        self.stdout.write(
            "index completeness: "
            f"complete={report.get('complete')} "
            f"indexed={report.get('indexed_count')}/{report.get('total_count')} "
            f"missing={report.get('missing_count')} "
            f"drift={report.get('drift_count')} extra={report.get('extra_count')} "
            f"sparse_ready={report.get('sparse_ready')} "
            f"reason={report.get('partial_reason') or '-'}"
        )
        for entry in (report.get("gap") or [])[:20]:
            self.stdout.write(
                f"  gap: {entry.get('entity_type')} {entry.get('entity_id')} "
                f"({entry.get('reason')})"
            )

    def _emit_reconcile_human(self, report: dict[str, Any]) -> None:
        totals = report.get("totals", {})
        self.stdout.write(
            f"reconcile status={report.get('status')} backend={report.get('backend')} "
            f"processed={totals.get('processed')} succeeded={totals.get('succeeded')} "
            f"failed={totals.get('failed')} remaining={totals.get('remaining')} "
            f"missing_before={totals.get('missing_before')} "
            f"drift_before={totals.get('drift_before')} "
            f"extra_before={totals.get('extra_before')}"
        )
        if report.get("error"):
            self.stdout.write(f"error: {report['error']}")
        completeness = report.get("completeness") or {}
        if completeness:
            self._emit_completeness_human(completeness)

    @staticmethod
    def _check_failure_message(report: dict[str, Any]) -> str:
        return (
            "artifact index is not complete: "
            f"indexed={report.get('indexed_count')}/{report.get('total_count')} "
            f"missing={report.get('missing_count')} "
            f"drift={report.get('drift_count')} extra={report.get('extra_count')} "
            f"complete={report.get('complete')} "
            f"reason={report.get('partial_reason') or report.get('error') or 'gap'}"
        )
