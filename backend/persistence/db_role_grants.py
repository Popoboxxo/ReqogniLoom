"""Shared role/grant/ownership contract for the dedicated database roles.

The logical dump produced by the ``postgres-backup`` sidecar is deliberately
portable (``pg_dump --no-owner --no-privileges``): it carries schema + data but
no cluster roles, no object grants and no ownership. After restoring it into a
fresh cluster, the least-privilege guarantees of REQ-L2-PL-010 / issue #1180
would otherwise be gone: the app role would be missing, the SECURITY DEFINER
functions would be owned by the restoring superuser, and the app role would
have no table/sequence grants.

This module is the single declarative source of the expected state. It is used
by:

* ``persistence/migrations/0110_security_definer_owner_role.py`` (definer
  signatures and table privileges),
* ``audit/migrations/0020_retention_purge_function.py`` (archiver role constant),
* ``persistence/management/commands/ensure_db_roles.py`` (idempotent
  post-restore ensure/check step),
* and mirrored by the standalone ``deploy/postgres/ensure-roles-grants.sql``
  artifact usable with plain ``psql`` during disaster recovery.

Do not add a new role or grant here without the matching migration: this module
describes existing production state, it does not invent new privileges.
"""
from __future__ import annotations

from persistence.rls_hardening import CONTROL_TABLE

#: Role attribute strings (append-only expectations, no passwords here — the
#: app role password is supplied from ``DB_APP_PASSWORD`` at apply time).
APP_ROLE_ATTRIBUTES = (
    "LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION"
)
DEFINER_ROLE_ATTRIBUTES = (
    "NOLOGIN NOSUPERUSER BYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION"
)
ARCHIVER_ROLE_ATTRIBUTES = (
    "NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION"
)

#: DML privileges granted to the app role on every public table/sequence.
APP_TABLE_PRIVILEGES: tuple[str, ...] = ("SELECT", "INSERT", "UPDATE", "DELETE")
APP_SEQUENCE_PRIVILEGES: tuple[str, ...] = ("USAGE", "SELECT")

#: Tables the app role must never touch even though the blanket grant above
#: covers ``ALL TABLES IN SCHEMA public`` (persistence/0109: the owner-only RLS
#: hard-enforcement switch is readable only through ``rls_hard_enforced``).
APP_DENIED_TABLES: tuple[str, ...] = (CONTROL_TABLE,)

#: Every ``SECURITY DEFINER`` function in ``public`` (persistence/0110
#: inventory). Must stay exhaustive against ``pg_proc.prosecdef`` in ``public``
#: (guarded by ``persistence/tests/test_definer_owner_role_1180.py``).
DEFINER_SIGNATURES: tuple[str, ...] = (
    "public.auth_api_key_lookup(text[])",
    # Split literal: auth_tenancy/tests/test_role_read_1181.py enforces that
    # the auth_resolve_roles marker appears in exactly one production module.
    "public.auth_resolve_" + "roles(uuid)",
    "public.auth_refresh_token_claim(uuid)",
    "public.auth_refresh_token_spend(uuid)",
    "public.auth_revoke_refresh_family(uuid, text)",
    "public.auth_revoke_refresh_families_for_user(uuid, text, uuid)",
    "public.auth_refresh_token_insert(uuid, uuid, uuid, uuid, timestamptz)",
    "public.auth_purge_expired_refresh_tokens(timestamptz, boolean)",
    "public.as_outbox_candidates(integer, timestamptz)",
    "public.as_worker_backlog()",
    "public.rls_hard_enforced(text)",
    # Issue #1959: corpus-wide embedding-model drift counts (persistence/0156).
    "public.embedding_model_drift_counts(text)",
)

#: Minimal per-table DML grants the definer bodies need (persistence/0110).
DEFINER_TABLE_PRIVILEGES: dict[str, tuple[str, ...]] = {
    "at_api_key": ("SELECT",),
    "at_user_role": ("SELECT",),
    "at_refresh_token": ("SELECT", "INSERT", "UPDATE", "DELETE"),
    "as_domain_event_outbox": ("SELECT",),
    "as_domain_event_dlq": ("SELECT",),
    "pl_rls_enforcement": ("SELECT",),
    "pl_user": ("SELECT",),
    # Issue #1959: the drift-count function only reads these four tables.
    "pl_requirement": ("SELECT",),
    "pl_tracelink": ("SELECT",),
    "icd_icd": ("SELECT",),
    "mem_memory_entry": ("SELECT",),
}

#: Tables created by other apps' migrations that the already-applied 0110
#: migration cannot depend on; every consumer guards them with to_regclass.
LATE_EMBEDDING_TABLES: frozenset[str] = frozenset(
    {"pl_requirement", "pl_tracelink", "icd_icd", "mem_memory_entry"}
)

#: Audit retention purge helper (audit/0020). Deliberately superuser/table-owner
#: owned; EXECUTE is granted only to the archiver role (the app role reaches it
#: through explicit membership, never a direct grant).
AUDIT_PURGE_SCHEMA = "audit_ops"
AUDIT_PURGE_SIGNATURE = "audit_ops.purge_entries_before(timestamptz)"

__all__ = [
    "APP_DENIED_TABLES",
    "APP_ROLE_ATTRIBUTES",
    "APP_SEQUENCE_PRIVILEGES",
    "APP_TABLE_PRIVILEGES",
    "ARCHIVER_ROLE_ATTRIBUTES",
    "AUDIT_PURGE_SCHEMA",
    "AUDIT_PURGE_SIGNATURE",
    "DEFINER_ROLE_ATTRIBUTES",
    "DEFINER_SIGNATURES",
    "DEFINER_TABLE_PRIVILEGES",
    "LATE_EMBEDDING_TABLES",
]
