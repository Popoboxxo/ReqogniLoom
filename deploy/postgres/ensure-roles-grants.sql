-- ReqogniLoom — idempotent post-restore role/grant/definer-ownership ensure (#2701)
--
-- WHY THIS EXISTS
--   The postgres-backup sidecar dumps with `pg_dump --no-owner --no-privileges`
--   for a portable logical dump. That dump carries schema + data only: cluster
--   roles, object grants, ALTER DEFAULT PRIVILEGES and SECURITY DEFINER function
--   ownership are NOT in it. Restoring it into a fresh PostgreSQL cluster would
--   silently drop the least-privilege posture (REQ-L2-PL-010 / issue #1180).
--
--   This artifact mirrors the exact DDL the real migrations install:
--     * persistence/migrations/0048_app_role.py
--     * persistence/migrations/0110_security_definer_owner_role.py
--     * audit/migrations/0020_retention_purge_function.py
--     * each SECURITY DEFINER function's REVOKE PUBLIC / GRANT EXECUTE surface
--   The Django twin is `python manage.py ensure_db_roles` (and `--check`).
--
-- USAGE (run on the target database as a superuser/owner role after restore)
--   psql -v ON_ERROR_STOP=1 -d "$DB_NAME" -f deploy/postgres/ensure-roles-grants.sql
--
--   Environment / psql variables:
--     DB_APP_USER        (default reqogniloom_app)       — login app role
--     DB_APP_PASSWORD    (REQUIRED, env only)            — app role password
--     DB_DEFINER_USER    (default reqogniloom_definer)   — NOLOGIN BYPASSRLS owner
--     DB_ARCHIVER_USER   (default reqogniloom_archiver)  — NOLOGIN audit maintainer
--
--   Role names may also be passed via `-v app_role=... -v definer_role=...
--   -v archiver_role=...`; the password is read from DB_APP_PASSWORD via
--   psql's `\getenv` so it never appears in argv or shell history.
--
--   Idempotent. Requires superuser (CREATE/ALTER ROLE ... BYPASSRLS and
--   ALTER FUNCTION ... OWNER TO). Only the managed roles/objects are touched;
--   functions that do not exist yet are skipped (same existence guard as
--   migration 0110). Passwords are never written to the artifact; the app role
--   password is set from the environment on every run.

\set ON_ERROR_STOP on

\getenv app_role DB_APP_USER
\getenv definer_role DB_DEFINER_USER
\getenv archiver_role DB_ARCHIVER_USER
\getenv app_password DB_APP_PASSWORD

\if :{?app_role}
\else
\set app_role reqogniloom_app
\endif

\if :{?definer_role}
\else
\set definer_role reqogniloom_definer
\endif

\if :{?archiver_role}
\else
\set archiver_role reqogniloom_archiver
\endif

\if :{?app_password}
\else
\set app_password ''
\endif

-- psql variable interpolation is not used inside dollar-quoted DO bodies; carry
-- the values through session-local custom GUCs instead.
SET reqlo.ensure_app_role = :'app_role';
SET reqlo.ensure_definer_role = :'definer_role';
SET reqlo.ensure_archiver_role = :'archiver_role';
SET reqlo.ensure_app_password = :'app_password';

-- 1. Roles: recreate/re-assert expected attributes and app password.
DO $ensure_roles$
DECLARE
    v_app text := current_setting('reqlo.ensure_app_role', true);
    v_definer text := current_setting('reqlo.ensure_definer_role', true);
    v_archiver text := current_setting('reqlo.ensure_archiver_role', true);
    v_password text := current_setting('reqlo.ensure_app_password', true);
    v_exists boolean;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles WHERE rolname = current_user AND rolsuper
    ) THEN
        RAISE EXCEPTION
            'ensure-roles-grants.sql must run as a PostgreSQL superuser (current_user=%)',
            current_user;
    END IF;
    IF coalesce(v_app, '') = '' OR coalesce(v_definer, '') = ''
       OR coalesce(v_archiver, '') = '' THEN
        RAISE EXCEPTION
            'role names must be non-empty (app=%, definer=%, archiver=%)',
            v_app, v_definer, v_archiver;
    END IF;
    IF coalesce(v_password, '') = '' THEN
        RAISE EXCEPTION
            'DB_APP_PASSWORD must be set before running ensure-roles-grants.sql';
    END IF;

    SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname = v_app) INTO v_exists;
    IF v_exists THEN
        EXECUTE format(
            'ALTER ROLE %I WITH LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB '
            'NOCREATEROLE NOREPLICATION PASSWORD %L',
            v_app, v_password);
    ELSE
        EXECUTE format(
            'CREATE ROLE %I WITH LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB '
            'NOCREATEROLE NOREPLICATION PASSWORD %L',
            v_app, v_password);
    END IF;

    SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname = v_definer) INTO v_exists;
    IF v_exists THEN
        EXECUTE format(
            'ALTER ROLE %I WITH NOLOGIN NOSUPERUSER BYPASSRLS NOCREATEDB '
            'NOCREATEROLE NOREPLICATION',
            v_definer);
    ELSE
        EXECUTE format(
            'CREATE ROLE %I WITH NOLOGIN NOSUPERUSER BYPASSRLS NOCREATEDB '
            'NOCREATEROLE NOREPLICATION',
            v_definer);
    END IF;

    SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname = v_archiver) INTO v_exists;
    IF v_exists THEN
        EXECUTE format(
            'ALTER ROLE %I WITH NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB '
            'NOCREATEROLE NOREPLICATION',
            v_archiver);
    ELSE
        EXECUTE format(
            'CREATE ROLE %I WITH NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB '
            'NOCREATEROLE NOREPLICATION',
            v_archiver);
    END IF;
END
$ensure_roles$;

-- 2. App-role grants (mirrors persistence/0048_app_role.py).
DO $app_connect$
DECLARE
    v_app text := current_setting('reqlo.ensure_app_role', true);
BEGIN
    EXECUTE format(
        'GRANT CONNECT ON DATABASE %I TO %I', current_database(), v_app);
END
$app_connect$;

GRANT USAGE ON SCHEMA public TO :"app_role";
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO :"app_role";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO :"app_role";
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO :"app_role";
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO :"app_role";

-- The RLS hard-enforcement control table is owner-only (persistence/0109):
-- the blanket grant above must not leave the app role able to read or write it.
DO $control_table$
DECLARE
    v_app text := current_setting('reqlo.ensure_app_role', true);
BEGIN
    IF to_regclass('public.pl_rls_enforcement') IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON TABLE public.pl_rls_enforcement FROM PUBLIC';
        EXECUTE format(
            'REVOKE ALL ON TABLE public.pl_rls_enforcement FROM %I', v_app);
    END IF;
END
$control_table$;

-- 3. Definer-role usage + explicit per-table DML grants (mirrors migration 0110).
DO $definer_grants$
DECLARE
    v_definer text := current_setting('reqlo.ensure_definer_role', true);
    rec record;
BEGIN
    EXECUTE format('GRANT USAGE ON SCHEMA public TO %I', v_definer);
    FOR rec IN
        SELECT * FROM (VALUES
            ('at_api_key', 'SELECT'),
            ('at_user_role', 'SELECT'),
            ('at_refresh_token', 'SELECT, INSERT, UPDATE, DELETE'),
            ('as_domain_event_outbox', 'SELECT'),
            ('as_domain_event_dlq', 'SELECT'),
            ('pl_rls_enforcement', 'SELECT'),
            ('pl_user', 'SELECT'),
            ('pl_requirement', 'SELECT'),
            ('pl_tracelink', 'SELECT'),
            ('icd_icd', 'SELECT'),
            ('mem_memory_entry', 'SELECT')
        ) AS t(table_name, privileges)
    LOOP
        IF to_regclass(format('public.%I', rec.table_name)) IS NOT NULL THEN
            EXECUTE format(
                'GRANT %s ON public.%I TO %I',
                rec.privileges, rec.table_name, v_definer);
        END IF;
    END LOOP;
END
$definer_grants$;

-- 4. SECURITY DEFINER functions: dedicated owner + app-only EXECUTE surface.
--    Without this, --no-owner leaves them owned by the restoring superuser and
--    --no-privileges restores PostgreSQL's default PUBLIC EXECUTE.
DO $definer_functions$
DECLARE
    v_app text := current_setting('reqlo.ensure_app_role', true);
    v_definer text := current_setting('reqlo.ensure_definer_role', true);
    rec record;
BEGIN
    FOR rec IN
        SELECT * FROM (VALUES
            ('public.auth_api_key_lookup(text[])'),
            ('public.auth_resolve_roles(uuid)'),
            ('public.auth_refresh_token_claim(uuid)'),
            ('public.auth_refresh_token_spend(uuid)'),
            ('public.auth_revoke_refresh_family(uuid, text)'),
            ('public.auth_revoke_refresh_families_for_user(uuid, text, uuid)'),
            ('public.auth_refresh_token_insert(uuid, uuid, uuid, uuid, timestamptz)'),
            ('public.auth_purge_expired_refresh_tokens(timestamptz, boolean)'),
            ('public.as_outbox_candidates(integer, timestamptz)'),
            ('public.as_worker_backlog()'),
            ('public.rls_hard_enforced(text)'),
            ('public.embedding_model_drift_counts(text)')
        ) AS t(signature)
    LOOP
        IF to_regprocedure(rec.signature) IS NOT NULL THEN
            EXECUTE format(
                'ALTER FUNCTION %s OWNER TO %I', rec.signature, v_definer);
            EXECUTE format(
                'REVOKE ALL ON FUNCTION %s FROM PUBLIC', rec.signature);
            EXECUTE format(
                'GRANT EXECUTE ON FUNCTION %s TO %I', rec.signature, v_app);
        END IF;
    END LOOP;
END
$definer_functions$;

-- 5. Audit retention helper grants/membership (mirrors audit/0020). The
--    function stays owned by the migration/table-owner superuser by design.
DO $audit_grants$
DECLARE
    v_app text := current_setting('reqlo.ensure_app_role', true);
    v_archiver text := current_setting('reqlo.ensure_archiver_role', true);
BEGIN
    EXECUTE format('GRANT %I TO %I', v_archiver, v_app);
    IF to_regnamespace('audit_ops') IS NOT NULL THEN
        EXECUTE format(
            'GRANT USAGE ON SCHEMA audit_ops TO %I, %I', v_archiver, v_app);
    END IF;
    IF to_regprocedure('audit_ops.purge_entries_before(timestamptz)') IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON FUNCTION audit_ops.purge_entries_before(timestamptz) FROM PUBLIC';
        EXECUTE format(
            'REVOKE ALL ON FUNCTION audit_ops.purge_entries_before(timestamptz) FROM %I',
            v_app);
        EXECUTE format(
            'GRANT EXECUTE ON FUNCTION audit_ops.purge_entries_before(timestamptz) TO %I',
            v_archiver);
    END IF;
END
$audit_grants$;
