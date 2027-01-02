"""Static guards for issue #2701: restore must not drop roles/grants/ownership.

The portable backup dump uses ``pg_dump --no-owner --no-privileges``, so a
restore into a fresh cluster loses cluster roles, object grants, default
privileges and SECURITY DEFINER ownership. The fix is a three-part contract:

1. the ``postgres-backup`` sidecar emits a companion ``.roles.sql`` artifact
   (``pg_dumpall --roles-only --no-role-passwords``),
2. ``deploy/postgres/ensure-roles-grants.sql`` and
   ``backend/persistence/management/commands/ensure_db_roles.py`` are the
   idempotent post-restore ensure/check steps,
3. ``deploy/verify-restore.sh`` proves the contract end-to-end against a real
   throwaway Postgres (roles, attributes, grants, default privileges, definer
   ownership, extension) while keeping the 15-table/atomic rollback gate.

These are static, dependency-light checks (stdlib + PyYAML, already used in the
``agent-templates-test`` CI job). Runtime behaviour is exercised by
``deploy/verify-restore.sh`` itself in the deploy pipeline.
"""
from __future__ import annotations

import py_compile
import subprocess
import tempfile
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE = REPO_ROOT / "deploy" / "docker-compose.yml"
VERIFY_RESTORE = REPO_ROOT / "deploy" / "verify-restore.sh"
ENSURE_SQL = REPO_ROOT / "deploy" / "postgres" / "ensure-roles-grants.sql"
ENSURE_COMMAND = (
    REPO_ROOT
    / "backend"
    / "persistence"
    / "management"
    / "commands"
    / "ensure_db_roles.py"
)
DB_ROLES = REPO_ROOT / "backend" / "persistence" / "db_roles.py"
DB_ROLE_GRANTS = REPO_ROOT / "backend" / "persistence" / "db_role_grants.py"
MIGRATION_0110 = (
    REPO_ROOT
    / "backend"
    / "persistence"
    / "migrations"
    / "0110_security_definer_owner_role.py"
)
MIGRATION_AUDIT_0020 = (
    REPO_ROOT / "backend" / "audit" / "migrations" / "0020_retention_purge_function.py"
)
RUNBOOK = REPO_ROOT / "docs" / "DEPLOY_RUNBOOK.md"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"

#: Independent copy of the #1180 definer inventory (the runtime test
#: ``test_definer_owner_role_1180.py`` pins the same contract against the DB).
DEFINER_SIGNATURES: tuple[str, ...] = (
    "public.auth_api_key_lookup(text[])",
    "public.auth_resolve_roles(uuid)",
    "public.auth_refresh_token_claim(uuid)",
    "public.auth_refresh_token_spend(uuid)",
    "public.auth_revoke_refresh_family(uuid, text)",
    "public.auth_revoke_refresh_families_for_user(uuid, text, uuid)",
    "public.auth_refresh_token_insert(uuid, uuid, uuid, uuid, timestamptz)",
    "public.auth_purge_expired_refresh_tokens(timestamptz, boolean)",
    "public.as_outbox_candidates(integer, timestamptz)",
    "public.as_worker_backlog()",
    "public.rls_hard_enforced(text)",
    "public.embedding_model_drift_counts(text)",
)


def _backup_command() -> str:
    document = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    command = document["services"]["postgres-backup"]["command"]
    if isinstance(command, list):
        command = "\n".join(command)
    assert "$$" in command, "postgres-backup command lost Compose $$ escaping"
    return command.replace("$$", "$")


def test_sidecar_emits_roles_companion_without_breaking_dump_contract() -> None:
    raw_document = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    env = raw_document["services"]["postgres-backup"].get("environment") or {}
    assert "BACKUP_ROLES_ENABLED" in env, (
        "postgres-backup must expose BACKUP_ROLES_ENABLED (#2701)"
    )
    command = _backup_command()
    assert "--no-owner --no-privileges" in command, (
        "portable dump flags changed; re-check the #2701 restore contract"
    )
    assert "pg_dumpall" in command
    assert "--roles-only" in command
    assert "--no-role-passwords" in command, (
        "companion roles artifact must not leak password verifiers"
    )
    assert ".roles.sql" in command, (
        "companion roles artifact name must be discoverable (.roles.sql)"
    )
    assert "prune_old" in command and "reqogniloom_*.sql.gz" in command, (
        "existing dump discovery/pruning glob must stay intact"
    )


def test_sidecar_command_is_valid_bash() -> None:
    command = _backup_command()
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "backup.sh"
        script.write_text(command, encoding="utf-8", newline="\n")
        result = subprocess.run(
            ["bash", "-n", str(script)],
            capture_output=True,
            text=True,
            check=False,
        )
    assert result.returncode == 0, result.stderr


def test_verify_restore_is_valid_bash_and_keeps_existing_gate() -> None:
    result = subprocess.run(
        ["bash", "-n", str(VERIFY_RESTORE)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    text = VERIFY_RESTORE.read_text(encoding="utf-8")
    for needle in (
        "EXPECTED_TABLES=15",
        "--single-transaction",
        "rollback",
        "ALL CASES PASSED",
        "COPY ",
    ):
        assert needle in text, f"verify-restore lost existing gate token {needle!r}"


def test_verify_restore_asserts_roles_grants_and_definer_ownership() -> None:
    text = VERIFY_RESTORE.read_text(encoding="utf-8")
    required_tokens = (
        "ensure-roles-grants.sql",
        "companion roles artifact",
        "rolcanlogin",
        "rolsuper",
        "rolbypassrls",
        "has_table_privilege",
        "has_sequence_privilege",
        "smoke_acl_probe",  # behavioural ALTER DEFAULT PRIVILEGES check
        "public.rls_hard_enforced(text)",
        "SECURITY DEFINER function owned by",
        "pg_has_role",
        "audit_ops.purge_entries_before(timestamptz)",
        "pg_extension",
        "extname='vector'",
        "reqogniloom_app",
        "reqogniloom_definer",
        "reqogniloom_archiver",
    )
    missing = [token for token in required_tokens if token not in text]
    assert not missing, f"verify-restore.sh missing #2701 assertions: {missing}"


def test_ensure_sql_artifact_covers_roles_grants_and_definer_functions() -> None:
    assert ENSURE_SQL.is_file(), "DR ensure SQL artifact is missing"
    text = ENSURE_SQL.read_text(encoding="utf-8")
    assert "\\getenv app_password DB_APP_PASSWORD" in text, (
        "artifact must read DB_APP_PASSWORD from the environment, not argv"
    )
    for role_default in (
        "reqogniloom_app",
        "reqogniloom_definer",
        "reqogniloom_archiver",
    ):
        assert role_default in text, f"artifact does not default role {role_default}"
    for attribute in ("LOGIN", "NOLOGIN", "NOSUPERUSER", "BYPASSRLS", "NOBYPASSRLS"):
        assert attribute in text, f"artifact misses role attribute {attribute}"
    for keyword in (
        "GRANT CONNECT ON DATABASE",
        "GRANT USAGE ON SCHEMA public",
        "ON ALL TABLES IN SCHEMA public",
        "ON ALL SEQUENCES IN SCHEMA public",
        "ALTER DEFAULT PRIVILEGES",
        "ALTER FUNCTION",
        "OWNER TO",
        "REVOKE ALL ON FUNCTION",
        "GRANT EXECUTE ON FUNCTION",
        "audit_ops.purge_entries_before(timestamptz)",
        "public.pl_rls_enforcement",
    ):
        assert keyword in text, f"artifact misses {keyword!r}"
    missing_signatures = [sig for sig in DEFINER_SIGNATURES if sig not in text]
    assert not missing_signatures, (
        f"ensure SQL artifact drifted from #1180 definer inventory: {missing_signatures}"
    )


def test_management_command_source_compiles_and_shares_the_contract() -> None:
    for path in (ENSURE_COMMAND, DB_ROLE_GRANTS, DB_ROLES):
        assert path.is_file(), f"missing {path}"
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / (path.stem + ".pyc")
            py_compile.compile(str(path), cfile=str(target), doraise=True)
    command_text = ENSURE_COMMAND.read_text(encoding="utf-8")
    for token in (
        "class Command(BaseCommand)",
        '"--check"',
        "DB_APP_PASSWORD",
        "APP_DB_ROLE",
        "DEFINER_DB_ROLE",
        "ARCHIVER_DB_ROLE",
        "ALTER DEFAULT PRIVILEGES",
        "ALTER FUNCTION",
        "OWNER TO",
        "REVOKE ALL ON FUNCTION",
        "GRANT EXECUTE ON FUNCTION",
        "APP_DENIED_TABLES",
        "AUDIT_PURGE_SIGNATURE",
    ):
        assert token in command_text, f"ensure_db_roles.py missing {token!r}"

    # Plain string-concatenation literals (used for the auth_resolve_roles
    # marker so the #1181 single-module guard stays satisfied) are normalised
    # back to the runtime signature text before checking.
    grants_text = DB_ROLE_GRANTS.read_text(encoding="utf-8").replace('" + "', "")
    for signature in DEFINER_SIGNATURES:
        assert signature in grants_text, (
            f"db_role_grants.py drifted from #1180 inventory: {signature}"
        )
    for role_attr in (
        "LOGIN NOSUPERUSER NOBYPASSRLS",
        "NOLOGIN NOSUPERUSER BYPASSRLS",
        "NOLOGIN NOSUPERUSER NOBYPASSRLS",
    ):
        assert role_attr in grants_text, (
            f"db_role_grants.py misses expected role attributes {role_attr!r}"
        )


def test_real_migrations_use_the_shared_role_contract() -> None:
    migration_0110 = MIGRATION_0110.read_text(encoding="utf-8")
    assert "from persistence.db_role_grants import" in migration_0110
    assert "DEFINER_SIGNATURES" in migration_0110
    assert "DEFINER_TABLE_PRIVILEGES" in migration_0110
    audit_0020 = MIGRATION_AUDIT_0020.read_text(encoding="utf-8")
    assert "ARCHIVER_DB_ROLE" in audit_0020
    assert "from persistence.db_roles import" in audit_0020
    db_roles = DB_ROLES.read_text(encoding="utf-8")
    assert 'config("DB_APP_USER"' in db_roles
    assert 'config("DB_DEFINER_USER"' in db_roles
    assert 'config("DB_ARCHIVER_USER"' in db_roles


def test_runbook_documents_restore_order_and_verification_gate() -> None:
    text = RUNBOOK.read_text(encoding="utf-8")
    for token in (
        "6.2a",
        ".roles.sql",
        "--no-role-passwords",
        "NICHT ausreichend",
        "ensure_db_roles",
        "deploy/postgres/ensure-roles-grants.sql",
        "ensure_db_roles --check",
        "verify-restore.sh",
        "Restore-Reihenfolge",
        "SECURITY DEFINER",
    ):
        assert token in text, f"DEPLOY_RUNBOOK.md missing #2701 detail {token!r}"


def test_new_script_test_is_wired_into_ci() -> None:
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "scripts/tests/test_restore_gate_2701.py" in workflow, (
        "scripts/tests/test_restore_gate_2701.py must be executed by the CI "
        "agent-templates job (test_all_script_tests_wired)"
    )

