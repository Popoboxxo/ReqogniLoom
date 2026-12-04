"""D-1 / issue #1179: flip the owner-only RLS hard-enforcement switch.

The staged RLS policies are gated by a session GUC the application role can set
itself, so ``RLS_AS_ENFORCED``/``RLS_PREAUTH_ENFORCED`` alone are not a security
boundary. ``persistence.rls_hardening`` adds an owner-controlled control row
that the app role can only read through a ``SECURITY DEFINER`` function. This
command flips that row.

It must run with the **owner** connection (the ``migrate`` service's ``DB_USER``),
never with ``reqogniloom_app``: the app role has no privilege on the control
table by design. The deploy ``migrate`` command calls it after ``migrate`` while
``RLS_HARD_ENFORCE`` is true.
"""
from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from persistence.rls_hardening import CONTROL_SCOPES, CONTROL_TABLE


class Command(BaseCommand):
    help = (
        "Enable (or disable) hard RLS enforcement for the staged policy scopes. "
        "Runs as the database owner; the app role cannot change this."
    )

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--disable",
            action="store_true",
            help="set hard_enforced=false for the selected scopes",
        )
        parser.add_argument(
            "--scope",
            action="append",
            choices=list(CONTROL_SCOPES),
            help="scope to change (repeatable; default: all scopes)",
        )
        parser.add_argument(
            "--check",
            action="store_true",
            help="only report the current state; exit 1 if any scope is not enforced",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="print what would change without writing",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        scopes = options["scope"] or list(CONTROL_SCOPES)
        target = not options["disable"]

        if options["check"]:
            states = self._read_states(scopes)
            for scope, enforced in states.items():
                self.stdout.write(f"{scope}: hard_enforced={enforced}")
            if not all(enforced for enforced in states.values()):
                raise CommandError("RLS hard enforcement is not active for every scope")
            return

        if options["dry_run"]:
            states = self._read_states(scopes)
            for scope, enforced in states.items():
                self.stdout.write(
                    f"{scope}: hard_enforced {enforced} -> {target} (dry run)"
                )
            return

        updated = self._write_states(scopes, target)
        if updated == 0:
            raise CommandError(
                f"no rows updated in public.{CONTROL_TABLE} for scopes {scopes}; "
                "run `python manage.py migrate` first and ensure DB_USER is the owner"
            )
        states = self._read_states(scopes)
        for scope, enforced in states.items():
            self.stdout.write(
                self.style.SUCCESS(f"{scope}: hard_enforced={enforced}")
            )

    @staticmethod
    def _read_states(scopes: list[str]) -> dict[str, bool]:
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regclass(%s)", [f"public.{CONTROL_TABLE}"])
            if cursor.fetchone()[0] is None:
                raise CommandError(
                    f"public.{CONTROL_TABLE} does not exist; run `migrate` first"
                )
            cursor.execute(
                f"SELECT scope, hard_enforced FROM public.{CONTROL_TABLE} "
                "WHERE scope = ANY(%s)",
                [scopes],
            )
            return {scope: bool(enforced) for scope, enforced in cursor.fetchall()}

    @staticmethod
    def _write_states(scopes: list[str], target: bool) -> int:
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regclass(%s)", [f"public.{CONTROL_TABLE}"])
            if cursor.fetchone()[0] is None:
                raise CommandError(
                    f"public.{CONTROL_TABLE} does not exist; run `migrate` first"
                )
            try:
                cursor.execute(
                    f"UPDATE public.{CONTROL_TABLE} "
                    "SET hard_enforced = %s WHERE scope = ANY(%s)",
                    [target, scopes],
                )
            except Exception as exc:  # noqa: BLE001 — surface the owner-role hint
                raise CommandError(
                    "could not update the RLS control row — this command must run "
                    f"with the database owner (migrate DB_USER), not the app role: {exc}"
                ) from exc
            return cursor.rowcount
