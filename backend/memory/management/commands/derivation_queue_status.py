"""Report Honcho derivation-queue counters and error state (#2723).

Usage:
    python manage.py derivation_queue_status --tenant-id <uuid> [--observer <peer>]

Prints one JSON object; a non-Honcho backend reports ``available: false``.
Never mutates state and never raises on an unreachable engine.
"""
from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from memory.backends import get_memory_backend


class Command(BaseCommand):
    help = "Show Honcho derivation queue counters/error ratio (read-only)."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--tenant-id", required=True, help="Tenant UUID")
        parser.add_argument("--observer", default=None, help="Optional peer id")

    def handle(self, *args, **options) -> None:
        from uuid import UUID

        try:
            tenant_id = UUID(str(options["tenant_id"]))
        except (ValueError, TypeError) as exc:
            raise CommandError("tenant-id must be a UUID") from exc
        backend = get_memory_backend()
        diagnostics = getattr(backend, "queue_diagnostics", None)
        if not callable(diagnostics):
            payload = {
                "available": False,
                "backend": backend.name,
                "reason": "backend has no queue diagnostics",
            }
        else:
            payload = diagnostics(tenant_id, options["observer"])
        self.stdout.write(json.dumps(payload, sort_keys=True, default=str))
