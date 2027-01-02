"""Idempotent post-restore ensure/check for roles, grants and definer ownership.

Issue #2701. The ``postgres-backup`` sidecar dumps with
``pg_dump --no-owner --no-privileges`` for a portable logical backup. That dump
intentionally carries no cluster roles, no object grants and no ownership, so a
restore into a fresh PostgreSQL cluster would lose the least-privilege posture
of REQ-L2-PL-010 / issue #1180:

* ``reqogniloom_app`` (``APP_DB_ROLE``) would not exist,
* tables/sequences would carry no app-role grants and no ``ALTER DEFAULT
  PRIVILEGES``,
* every ``SECURITY DEFINER`` function in ``public`` would be owned by the
  restoring superuser (and keep PostgreSQL's default ``PUBLIC EXECUTE``),
* the audit retention function's archiver grants/membership would be gone.

This command re-creates/re-asserts exactly the state the real migrations install
(``persistence/migrations/0048_app_role.py``,
``persistence/migrations/0110_security_definer_owner_role.py``,
``audit/migrations/0020_retention_purge_function.py``) from the shared
declarative contract in ``persistence/db_role_grants.py``. It is idempotent and
safe to run repeatedly.

It must run on a **superuser/owner** connection (the ``migrate`` service's
``DB_USER``/``DB_PASSWORD``): creating a ``BYPASSRLS`` role and transferring
function ownership require superuser. ``DB_APP_PASSWORD`` must be set — same
requirement as migration 0048; no default password is ever invented. The app
role is never granted membership in the definer role.

Usage (post-restore / DR)::

    python manage.py ensure_db_roles
    python manage.py ensure_db_roles --check

``--check`` is read-only and exits non-zero when any expected role attribute,
grant, default privilege, or definer ownership has drifted.
"""
from __future__ import annotations

from typing import Any

from decouple import config
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from persistence.db_role_grants import (
    APP_DENIED_TABLES,
    APP_ROLE_ATTRIBUTES,
    APP_SEQUENCE_PRIVILEGES,
    APP_TABLE_PRIVILEGES,
    ARCHIVER_ROLE_ATTRIBUTES,
    AUDIT_PURGE_SCHEMA,
    AUDIT_PURGE_SIGNATURE,
    DEFINER_ROLE_ATTRIBUTES,
    DEFINER_SIGNATURES,
    DEFINER_TABLE_PRIVILEGES,
)
from persistence.db_roles import APP_DB_ROLE, ARCHIVER_DB_ROLE, DEFINER_DB_ROLE

#: Expected role attributes as returned by ``pg_roles``.
ROLE_ATTRIBUTE_EXPECTATIONS: tuple[
    tuple[str, dict[str, bool]], ...
] = (
    (
        APP_DB_ROLE,
        {
            "rolcanlogin": True,
            "rolsuper": False,
            "rolcreatedb": False,
            "rolcreaterole": False,
            "rolreplication": False,
            "rolbypassrls": False,
        },
    ),
    (
        DEFINER_DB_ROLE,
        {
            "rolcanlogin": False,
            "rolsuper": False,
            "rolcreatedb": False,
            "rolcreaterole": False,
            "rolreplication": False,
            "rolbypassrls": True,
        },
    ),
    (
        ARCHIVER_DB_ROLE,
        {
            "rolcanlogin": False,
            "rolsuper": False,
            "rolcreatedb": False,
            "rolcreaterole": False,
            "rolreplication": False,
            "rolbypassrls": False,
        },
    ),
)


def _quote_ident(name: str) -> str:
    """Quote a PostgreSQL identifier, doubling embedded double quotes."""
    return '"' + name.replace('"', '""') + '"'


class Command(BaseCommand):
    help = (
        "Idempotently (re)create/re-assert the ReqogniLoom database roles, "
        "grants, default privileges and SECURITY DEFINER function ownership "
        "(post-restore DR step, issue #2701). Run with the owner connection."
    )

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--check",
            action="store_true",
            help=(
                "Read-only verification of roles, grants, default privileges and "
                "definer ownership; exit non-zero on any drift."
            ),
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if connection.vendor != "postgresql":
            raise CommandError(
                "ensure_db_roles requires a PostgreSQL connection "
                f"(current vendor: {connection.vendor!r})"
            )
        if options.get("check"):
            self._check()
            self.stdout.write(
                self.style.SUCCESS("ensure_db_roles: all checks passed")
            )
            return

        self._apply()
        self.stdout.write(
            self.style.SUCCESS(
                "ensure_db_roles: roles, grants, default privileges and "
                "SECURITY DEFINER ownership ensured"
            )
        )

    # ------------------------------------------------------------------
    # Apply path (idempotent)
    # ------------------------------------------------------------------

    def _apply(self) -> None:
        app_password = config("DB_APP_PASSWORD", default=None)
        if not app_password:
            raise CommandError(
                "DB_APP_PASSWORD must be set to (re)create/update the "
                "least-privilege app role — no default password is provided "
                "(same requirement as persistence/migrations/0048_app_role.py)."
            )
        with transaction.atomic(), connection.cursor() as cursor:
            self._require_superuser(cursor)
            # Serialise concurrent ensure runs (e.g. two DR operators or a
            # migration and a repair) inside this transaction.
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                ["ensure_db_roles"],
            )
            self._ensure_role(
                cursor,
                APP_DB_ROLE,
                APP_ROLE_ATTRIBUTES,
                app_password,
            )
            self._ensure_role(
                cursor, DEFINER_DB_ROLE, DEFINER_ROLE_ATTRIBUTES
            )
            self._ensure_role(
                cursor, ARCHIVER_DB_ROLE, ARCHIVER_ROLE_ATTRIBUTES
            )
            self._apply_grants(cursor)

    @staticmethod
    def _require_superuser(cursor: Any) -> None:
        cursor.execute(
            "SELECT current_user, "
            "(SELECT rolsuper FROM pg_roles WHERE rolname = current_user)"
        )
        current_user, is_superuser = cursor.fetchone()
        if not is_superuser:
            raise CommandError(
                "ensure_db_roles must run as a PostgreSQL superuser "
                f"(current_user={current_user!r}). Creating BYPASSRLS roles and "
                "transferring SECURITY DEFINER function ownership requires it; "
                "use the migrate/owner connection (DB_USER/DB_PASSWORD), never "
                "the app role."
            )

    @staticmethod
    def _ensure_role(
        cursor: Any,
        name: str,
        attributes: str,
        role_secret: str | None = None,
    ) -> None:
        quoted = _quote_ident(name)
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [name])
        exists = cursor.fetchone() is not None
        verb = "ALTER" if exists else "CREATE"
        if role_secret is None:
            cursor.execute(f"{verb} ROLE {quoted} WITH {attributes}")
        else:
            # The credential is bound as a protocol parameter, never interpolated.
            cursor.execute(
                f"{verb} ROLE {quoted} WITH {attributes} PASSWORD %s",
                [role_secret],
            )

    def _apply_grants(self, cursor: Any) -> None:
        q_app = _quote_ident(APP_DB_ROLE)
        q_definer = _quote_ident(DEFINER_DB_ROLE)
        q_archiver = _quote_ident(ARCHIVER_DB_ROLE)
        db_name = connection.settings_dict["NAME"]

        # App role grants — mirror persistence/migrations/0048_app_role.py.
        cursor.execute(
            f"GRANT CONNECT ON DATABASE {_quote_ident(db_name)} TO {q_app}"
        )
        cursor.execute(f"GRANT USAGE ON SCHEMA public TO {q_app}")
        table_privs = ", ".join(APP_TABLE_PRIVILEGES)
        seq_privs = ", ".join(APP_SEQUENCE_PRIVILEGES)
        cursor.execute(
            f"GRANT {table_privs} ON ALL TABLES IN SCHEMA public TO {q_app}"
        )
        cursor.execute(
            f"GRANT {seq_privs} ON ALL SEQUENCES IN SCHEMA public TO {q_app}"
        )
        cursor.execute(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
            f"GRANT {table_privs} ON TABLES TO {q_app}"
        )
        cursor.execute(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
            f"GRANT {seq_privs} ON SEQUENCES TO {q_app}"
        )

        # The RLS hard-enforcement control table is owner-only (0109): the app
        # role must NOT receive the blanket CRUD grant above on it.
        for denied in APP_DENIED_TABLES:
            if self._relation_exists(cursor, denied):
                qualified = f"public.{_quote_ident(denied)}"
                cursor.execute(f"REVOKE ALL ON TABLE {qualified} FROM PUBLIC")
                cursor.execute(
                    f"REVOKE ALL ON TABLE {qualified} FROM {q_app}"
                )

        # The app role must never be able to SET ROLE into the definer role
        # (0110 design); revoke any accidental membership.
        cursor.execute(f"REVOKE {q_definer} FROM {q_app}")

        # Definer role: explicit per-table DML grants (0110). Existing tables
        # only, matching the migration's existence-guarded late tables.
        cursor.execute(f"GRANT USAGE ON SCHEMA public TO {q_definer}")
        for table, privileges in DEFINER_TABLE_PRIVILEGES.items():
            if self._relation_exists(cursor, table):
                cursor.execute(
                    f"GRANT {', '.join(privileges)} ON "
                    f"public.{_quote_ident(table)} TO {q_definer}"
                )

        # SECURITY DEFINER functions: transfer ownership to the definer role
        # and restore the least-privilege EXECUTE surface (REVOKE PUBLIC, GRANT
        # app) that --no-privileges dropped from the dump.
        for signature in DEFINER_SIGNATURES:
            if not self._function_exists(cursor, signature):
                continue
            cursor.execute(f"ALTER FUNCTION {signature} OWNER TO {q_definer}")
            cursor.execute(
                f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC"
            )
            cursor.execute(
                f"GRANT EXECUTE ON FUNCTION {signature} TO {q_app}"
            )

        # Audit retention helper (audit/0020): schema usage, archiver-only
        # EXECUTE, app membership in archiver. The function itself stays owned
        # by the migration/table-owner superuser by design.
        if self._schema_exists(cursor, AUDIT_PURGE_SCHEMA):
            cursor.execute(
                f"GRANT USAGE ON SCHEMA {_quote_ident(AUDIT_PURGE_SCHEMA)} "
                f"TO {q_archiver}, {q_app}"
            )
        if self._function_exists(cursor, AUDIT_PURGE_SIGNATURE):
            cursor.execute(
                f"REVOKE ALL ON FUNCTION {AUDIT_PURGE_SIGNATURE} FROM PUBLIC"
            )
            cursor.execute(
                f"REVOKE ALL ON FUNCTION {AUDIT_PURGE_SIGNATURE} FROM {q_app}"
            )
            cursor.execute(
                f"GRANT EXECUTE ON FUNCTION {AUDIT_PURGE_SIGNATURE} TO {q_archiver}"
            )
        cursor.execute(f"GRANT {q_archiver} TO {q_app}")

    # ------------------------------------------------------------------
    # Read-only existence helpers / check path
    # ------------------------------------------------------------------

    @staticmethod
    def _relation_exists(cursor: Any, table: str) -> bool:
        cursor.execute("SELECT to_regclass(%s)", [f"public.{table}"])
        return cursor.fetchone()[0] is not None

    @staticmethod
    def _function_exists(cursor: Any, signature: str) -> bool:
        cursor.execute("SELECT to_regprocedure(%s)", [signature])
        return cursor.fetchone()[0] is not None

    @staticmethod
    def _schema_exists(cursor: Any, schema: str) -> bool:
        cursor.execute("SELECT to_regnamespace(%s)", [schema])
        return cursor.fetchone()[0] is not None

    def _check(self) -> None:
        failures: list[str] = []
        with connection.cursor() as cursor:
            self._check_roles(cursor, failures)
            self._check_app_grants(cursor, failures)
            self._check_default_privileges(cursor, failures)
            self._check_definer(cursor, failures)
            self._check_audit(cursor, failures)
        if failures:
            raise CommandError(
                f"ensure_db_roles --check found {len(failures)} problem(s):\n- "
                + "\n- ".join(failures)
            )

    def _check_roles(self, cursor: Any, failures: list[str]) -> None:
        for role, expected in ROLE_ATTRIBUTE_EXPECTATIONS:
            cursor.execute(
                "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, "
                "rolreplication, rolbypassrls FROM pg_roles WHERE rolname = %s",
                [role],
            )
            row = cursor.fetchone()
            if row is None:
                failures.append(f"role {role!r} does not exist")
                continue
            actual = dict(zip(expected.keys(), row))
            for key, want in expected.items():
                if actual[key] != want:
                    failures.append(
                        f"role {role!r}: {key}={actual[key]} (expected {want})"
                    )

    def _check_app_grants(self, cursor: Any, failures: list[str]) -> None:
        cursor.execute(
            "SELECT has_database_privilege(%s, current_database(), 'CONNECT')",
            [APP_DB_ROLE],
        )
        if not cursor.fetchone()[0]:
            failures.append(
                f"app role {APP_DB_ROLE!r} lacks CONNECT on the current database"
            )
        cursor.execute(
            "SELECT has_schema_privilege(%s, 'public', 'USAGE')", [APP_DB_ROLE]
        )
        if not cursor.fetchone()[0]:
            failures.append(
                f"app role {APP_DB_ROLE!r} lacks USAGE on schema public"
            )

        table_checks = " AND ".join(
            f"has_table_privilege(%s, c.oid, '{priv}')"
            for priv in APP_TABLE_PRIVILEGES
        )
        params: list[Any] = [APP_DB_ROLE] * len(APP_TABLE_PRIVILEGES)
        placeholders = ", ".join(["%s"] * len(APP_DENIED_TABLES))
        cursor.execute(
            "SELECT c.relname FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') "
            f"AND c.relname NOT IN ({placeholders}) "
            f"AND NOT ({table_checks}) ORDER BY c.relname",
            [*APP_DENIED_TABLES, *params],
        )
        for (table,) in cursor.fetchall():
            failures.append(
                f"app role {APP_DB_ROLE!r} lacks one of "
                f"{APP_TABLE_PRIVILEGES} on public.{table}"
            )

        seq_checks = " AND ".join(
            f"has_sequence_privilege(%s, c.oid, '{priv}')"
            for priv in APP_SEQUENCE_PRIVILEGES
        )
        cursor.execute(
            "SELECT c.relname FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind = 'S' "
            f"AND NOT ({seq_checks}) ORDER BY c.relname",
            [APP_DB_ROLE] * len(APP_SEQUENCE_PRIVILEGES),
        )
        for (sequence,) in cursor.fetchall():
            failures.append(
                f"app role {APP_DB_ROLE!r} lacks one of "
                f"{APP_SEQUENCE_PRIVILEGES} on public.{sequence}"
            )

        for denied in APP_DENIED_TABLES:
            if not self._relation_exists(cursor, denied):
                continue
            for priv in APP_TABLE_PRIVILEGES:
                cursor.execute(
                    "SELECT has_table_privilege(%s, %s, %s)",
                    [
                        APP_DB_ROLE,
                        f"public.{_quote_ident(denied)}",
                        priv,
                    ],
                )
                if cursor.fetchone()[0]:
                    failures.append(
                        f"app role {APP_DB_ROLE!r} must have no {priv} "
                        f"privilege on owner-only public.{denied}"
                    )

    def _check_default_privileges(
        self, cursor: Any, failures: list[str]
    ) -> None:
        cursor.execute(
            "SELECT d.defaclobjtype, a.privilege_type "
            "FROM pg_default_acl d "
            "JOIN pg_namespace n ON n.oid = d.defaclnamespace "
            "JOIN pg_roles r ON r.oid = d.defaclrole "
            "CROSS JOIN LATERAL aclexplode(d.defaclacl) a "
            "WHERE n.nspname = 'public' AND r.rolname = current_user "
            "AND a.grantee = (SELECT oid FROM pg_roles WHERE rolname = %s)",
            [APP_DB_ROLE],
        )
        actual: dict[str, set[str]] = {}
        for objtype, privilege in cursor.fetchall():
            actual.setdefault(objtype, set()).add(privilege)
        expected = {
            "r": set(APP_TABLE_PRIVILEGES),
            "S": set(APP_SEQUENCE_PRIVILEGES),
        }
        for objtype, wanted in expected.items():
            missing = wanted - actual.get(objtype, set())
            if missing:
                kind = "TABLES" if objtype == "r" else "SEQUENCES"
                failures.append(
                    "ALTER DEFAULT PRIVILEGES for app role is missing "
                    f"{sorted(missing)} on {kind} in schema public (for "
                    "objects created by the current role)"
                )

    def _check_definer(self, cursor: Any, failures: list[str]) -> None:
        cursor.execute(
            "SELECT pg_has_role(%s, %s, 'MEMBER')",
            [APP_DB_ROLE, DEFINER_DB_ROLE],
        )
        if cursor.fetchone()[0]:
            failures.append(
                f"app role {APP_DB_ROLE!r} must not be a member of "
                f"{DEFINER_DB_ROLE!r} (cannot SET ROLE into the definer)"
            )
        for signature in DEFINER_SIGNATURES:
            if not self._function_exists(cursor, signature):
                continue
            cursor.execute(
                "SELECT pg_get_userbyid(p.proowner), r.rolsuper "
                "FROM pg_proc p JOIN pg_roles r ON r.oid = p.proowner "
                "WHERE p.oid = %s::regprocedure",
                [signature],
            )
            row = cursor.fetchone()
            if row is None:
                failures.append(f"definer function {signature} not resolvable")
                continue
            owner, owner_superuser = row
            if owner != DEFINER_DB_ROLE:
                failures.append(
                    f"{signature} is owned by {owner!r}, expected "
                    f"{DEFINER_DB_ROLE!r}"
                )
            if owner_superuser:
                failures.append(
                    f"{signature} is owned by a superuser ({owner!r})"
                )
            cursor.execute(
                "SELECT has_function_privilege(%s, p.oid, 'EXECUTE') "
                "FROM pg_proc p WHERE p.oid = %s::regprocedure",
                [APP_DB_ROLE, signature],
            )
            if not cursor.fetchone()[0]:
                failures.append(
                    f"app role lacks EXECUTE on definer function {signature}"
                )
            cursor.execute(
                "SELECT count(*) FROM pg_proc p, LATERAL aclexplode("
                "coalesce(p.proacl, acldefault('f', p.proowner))) a "
                "WHERE p.oid = %s::regprocedure AND a.grantee = 0 "
                "AND a.privilege_type = 'EXECUTE'",
                [signature],
            )
            if cursor.fetchone()[0]:
                failures.append(
                    f"{signature} still grants EXECUTE to PUBLIC (direct ACL)"
                )

    def _check_audit(self, cursor: Any, failures: list[str]) -> None:
        if self._schema_exists(cursor, AUDIT_PURGE_SCHEMA):
            for role in (ARCHIVER_DB_ROLE, APP_DB_ROLE):
                cursor.execute(
                    "SELECT has_schema_privilege(%s, %s, 'USAGE')",
                    [role, AUDIT_PURGE_SCHEMA],
                )
                if not cursor.fetchone()[0]:
                    failures.append(
                        f"{role!r} lacks USAGE on schema {AUDIT_PURGE_SCHEMA}"
                    )
        cursor.execute(
            "SELECT pg_has_role(%s, %s, 'MEMBER')",
            [APP_DB_ROLE, ARCHIVER_DB_ROLE],
        )
        if not cursor.fetchone()[0]:
            failures.append(
                f"app role {APP_DB_ROLE!r} is not a member of "
                f"{ARCHIVER_DB_ROLE!r}"
            )
        if not self._function_exists(cursor, AUDIT_PURGE_SIGNATURE):
            return
        cursor.execute(
            "SELECT prosecdef FROM pg_proc WHERE oid = %s::regprocedure",
            [AUDIT_PURGE_SIGNATURE],
        )
        if not cursor.fetchone()[0]:
            failures.append(f"{AUDIT_PURGE_SIGNATURE} is not SECURITY DEFINER")
        cursor.execute(
            "SELECT has_function_privilege(%s, p.oid, 'EXECUTE') "
            "FROM pg_proc p WHERE p.oid = %s::regprocedure",
            [ARCHIVER_DB_ROLE, AUDIT_PURGE_SIGNATURE],
        )
        if not cursor.fetchone()[0]:
            failures.append(
                f"archiver role lacks EXECUTE on {AUDIT_PURGE_SIGNATURE}"
            )
        cursor.execute(
            "SELECT count(*) FROM pg_proc p, LATERAL aclexplode("
            "coalesce(p.proacl, acldefault('f', p.proowner))) a "
            "WHERE p.oid = %s::regprocedure AND a.grantee = 0 "
            "AND a.privilege_type = 'EXECUTE'",
            [AUDIT_PURGE_SIGNATURE],
        )
        if cursor.fetchone()[0]:
            failures.append(
                f"{AUDIT_PURGE_SIGNATURE} still grants EXECUTE to PUBLIC"
            )
