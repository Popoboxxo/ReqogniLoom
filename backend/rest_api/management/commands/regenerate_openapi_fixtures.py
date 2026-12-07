"""Regenerate the two committed OpenAPI fixtures (#2298).

Before this command existed there was no committed generator: both fixtures
were produced by hand and the ``_comment`` in the operations manifest told the
reader to "run spectacular, then update this file", which made every route
change a hand-edit of 660 JSON rows. Two gates compare the live drf-spectacular
document against these files (``test_schema_completeness_1388`` and
``test_openapi_contract_snapshot``), so a hand-edit could silently drift in
*shape* while still matching the pinned keys.

Usage (inside the test stack, from ``backend/``)::

    python manage.py regenerate_openapi_fixtures          # rewrite both files
    python manage.py regenerate_openapi_fixtures --check  # exit 1 on drift

The command is deliberately deterministic: operations are sorted by
``(path, method)``, component schema names are sorted alphabetically and the
``securitySchemes`` block is stored as a ``sort_keys=True`` JSON string, which
is exactly the shape the contract-snapshot gate parses. No timestamps, no
environment-dependent values.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from drf_spectacular.generators import SchemaGenerator

#: Keys in a ``paths`` entry that are not operations.
_NON_OPERATION_KEYS = {"parameters", "summary", "description", "servers", "$ref"}

#: Default fixture directory relative to this package (``rest_api/``).
_DEFAULT_FIXTURE_DIR = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures"
)

_MANIFEST_COMMENT = (
    "Committed inventory of every published (path, method) pair. Regenerate "
    "deliberately after adding/removing a route: "
    "python manage.py regenerate_openapi_fixtures (from backend/; in Docker the "
    "test stack). Never hand-edit. The gate fails on any drift in either "
    "direction so a dropped route cannot hide behind a new one."
)


def _extract_operations(schema: dict[str, Any]) -> list[dict[str, Any]]:
    """Every published operation, sorted by ``(path, method)``.

    Mirrors ``rest_api.tests.test_openapi_contract_snapshot._extract_operations``
    field for field — the snapshot gate compares the two structurally.
    """
    operations: list[dict[str, Any]] = []
    for path, path_item in schema.get("paths", {}).items():
        for method, operation in path_item.items():
            if method in _NON_OPERATION_KEYS or not isinstance(operation, dict):
                continue
            operations.append(
                {
                    "method": method,
                    "path": path,
                    "operationId": operation.get("operationId"),
                    "requestContentTypes": sorted(
                        operation.get("requestBody", {}).get("content", {}).keys()
                    ),
                    "responseCodes": sorted(operation.get("responses", {}).keys()),
                }
            )
    return sorted(operations, key=lambda entry: (entry["path"], entry["method"]))


def build_fixtures(schema: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the (manifest, snapshot) documents from one live schema."""
    operations = _extract_operations(schema)
    manifest = {
        "_comment": _MANIFEST_COMMENT,
        "operations": sorted([[op["path"], op["method"]] for op in operations]),
    }
    components = schema.get("components", {}) or {}
    snapshot = {
        "operations": operations,
        "schemas": sorted((components.get("schemas") or {}).keys()),
        "securitySchemes": json.dumps(
            components.get("securitySchemes") or {}, sort_keys=True
        ),
    }
    return manifest, snapshot


def _serialise(document: dict[str, Any]) -> str:
    return json.dumps(document, indent=2) + "\n"


class Command(BaseCommand):
    help = "Regenerate the committed OpenAPI fixtures (manifest + contract snapshot)."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--fixture-dir",
            type=Path,
            default=_DEFAULT_FIXTURE_DIR,
            help="Directory holding the two JSON fixtures (default: rest_api/tests/fixtures).",
        )
        parser.add_argument(
            "--check",
            action="store_true",
            help="Do not write; exit non-zero if either fixture is out of date.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        fixture_dir: Path = options["fixture_dir"]
        if not fixture_dir.is_dir():
            raise CommandError(f"fixture directory not found: {fixture_dir}")

        schema = SchemaGenerator().get_schema(request=None, public=True)
        manifest, snapshot = build_fixtures(schema)
        targets = {
            fixture_dir / "openapi_operations_manifest.json": _serialise(manifest),
            fixture_dir / "openapi_contract_snapshot.json": _serialise(snapshot),
        }

        stale: list[str] = []
        for path, content in targets.items():
            current = path.read_text(encoding="utf-8") if path.exists() else ""
            if current == content:
                continue
            if options["check"]:
                stale.append(str(path))
                continue
            path.write_text(content, encoding="utf-8")
            self.stdout.write(f"wrote {path}")

        if stale:
            raise CommandError(
                "OpenAPI fixtures are stale; run "
                "`python manage.py regenerate_openapi_fixtures`:\n"
                + "\n".join(stale)
            )
        if options["check"]:
            self.stdout.write(self.style.SUCCESS("OpenAPI fixtures are up to date."))
