"""
Django settings for ReqFlow.

Architecture: ARCH-L1-010 (PersistenceLayer) — PostgreSQL via Django ORM
Tenant-Isolation: ADR-03 — Row-Level via Custom Django Manager (placeholder, see ARCH-L1-011)
Preset/Rigor: ADR-04 — PresetConfigEngine is registered as installed app (ARCH-L1-008)

Environment variables (see .env.example for full list):
  DATABASE_URL or individual DB_* vars
  SECRET_KEY
  ALLOWED_HOSTS
  DJANGO_ALLOWED_HOSTS (overrides ALLOWED_HOSTS when non-empty; dev overlays)
  CSRF_TRUSTED_ORIGINS
  DJANGO_CSRF_TRUSTED_ORIGINS (overrides CSRF_TRUSTED_ORIGINS when non-empty; dev overlays)
  LLM_PROVIDER (mock|anthropic|openai|ollama)
  LLM_API_KEY
  DEBUG
  FIELD_ENCRYPTION_KEY (REQ-081 — Fernet key, required, no default)
"""
from __future__ import annotations

import os
import warnings
from datetime import timedelta
from pathlib import Path

from celery.schedules import crontab
from decouple import Csv, UndefinedValueError, config
from django.core.exceptions import ImproperlyConfigured

# Plan A T-A4-2 (review F5): the cadence grammar is shared with
# ``memory.tasks.consolidation_interval_minutes``, which re-reads the same
# variable at task time. That module is a stdlib-only leaf, so importing it this
# early is safe — same reasoning as ``rest_api.conditional_requests`` below.
from memory.consolidation_config import (
    CONSOLIDATION_INTERVAL_ENV as _CONSOLIDATION_INTERVAL_ENV,
    parse_consolidation_interval as _parse_consolidation_interval,
)

# #1397: the conditional-request paragraph of the published API description is
# produced by the same module that lists the operations honouring ``If-Match``,
# so the prose and the machine-readable allowlist cannot drift. Imported at
# module level (not inside ``SPECTACULAR_SETTINGS``) so a broken import is a
# startup error rather than a silently missing paragraph; the module is a
# constants-only leaf with no Django imports, so importing it this early is safe.
from rest_api.conditional_requests import CONDITIONAL_REQUESTS_DESCRIPTION

# Issue #2265: the prompt-template source configuration is validated at settings
# import (a bad git pin must abort startup, not show up at the first AI call).
# ``application.prompt_source`` is a stdlib-only leaf (it imports nothing from
# Django), so importing it this early cannot pull the app registry in.
from application.prompt_source import (
    PromptSourceConfig as _PromptSourceConfig,
    PromptSourceConfigError as _PromptSourceConfigError,
    validate_prompt_source_config as _validate_prompt_source_config,
)


def _get_required_secret(key: str) -> str:
    """
    Retrieve a required secret from the environment.

    If the environment variable is not set, raise ImproperlyConfigured
    with a clear error message including generation instructions.

    Args:
        key: Environment variable name (e.g., 'SECRET_KEY', 'AUTH_JWT_SECRET')

    Raises:
        ImproperlyConfigured: If the environment variable is not set.
    """
    # Use decouple so values from a local .env file keep working (not only
    # process environment variables, e.g. for manage.py outside Docker).
    value = config(key, default=None)
    if not value:
        raise ImproperlyConfigured(
            f"The {key} environment variable must be set and non-empty in production. "
            f"Generate a value with: python -c \"import secrets; print(secrets.token_urlsafe(64))\""
        )
    return value


# ---------------------------------------------------------------------------
# Weak-secret rejection (security audit finding #2 — CWE-798/CWE-1188)
# ---------------------------------------------------------------------------
# ``_get_required_secret`` only rejects EMPTY values, so a deployment that
# copies ``.env.example`` verbatim used to boot with a publicly known
# ``SECRET_KEY`` / ``AUTH_JWT_SECRET``. ``SECRET_KEY`` is not just Django
# configuration: it signs MFA challenges (auth_tenancy/services/mfa.py),
# workflow seals (workflow/signature_gate.py) and import-idempotency
# fingerprints (application/import_idempotency.py). A known value turns all of
# those from a barrier into a formality; a known ``AUTH_JWT_SECRET`` makes every
# HS256 access token forgeable — including its ``tenant_id``/``user_id`` claims.

_SECRET_MIN_LENGTH = 32

# Build-only marker, not a deployment secret: ``backend/Dockerfile`` runs
# ``manage.py collectstatic`` with throwaway values (``SECRET_KEY=build-only-dummy``
# and friends) because that step only needs *importable* settings — the values are
# never baked into the image environment. Rejecting this exact sentinel would
# break the image build, so it is exempt from the strength gate. Any other value —
# including the ``.env.example`` placeholders — is still checked. Moving the build
# to an explicit ``SECRET_STRENGTH_CHECK=off`` switch would remove this last
# exception (see the report); until then it is pinned by
# reqogniloom/tests/test_secret_strength.py.
_BUILD_ONLY_SECRETS: frozenset[str] = frozenset({"build-only-dummy"})

# Case-insensitive substrings that only ever occur in documentation templates,
# local dev fallbacks or CI fixtures. Kept as markers (not exact values) so a
# rotated placeholder still matches.
_WEAK_SECRET_MARKERS: tuple[str, ...] = (
    "change-me",
    "change_me",
    "changeme",
    "change-in-production",
    "your-secret",
    "yoursecret",
    "replace-me",
    "placeholder",
    "insecure",
    "dev-secret",
    "test-secret",
)


def _is_weak_secret(value: str) -> bool:
    """True when ``value`` is too short or carries a known placeholder marker.

    A pure helper on purpose: the decision must be testable without re-importing
    Django settings (the module-level gate below is evaluated once, at import).

    The image build's ``collectstatic`` sentinel is the only exemption — see
    ``_BUILD_ONLY_SECRETS``.
    """
    candidate = value.strip()
    if candidate in _BUILD_ONLY_SECRETS:
        return False
    candidate = candidate.casefold()
    if len(candidate) < _SECRET_MIN_LENGTH:
        return True
    return any(marker in candidate for marker in _WEAK_SECRET_MARKERS)


def _is_production_secret_context(django_env: str, settings_module: str) -> bool:
    """Decide whether the weak-secret gate applies to this process.

    Enforcement is deliberately keyed on ``DJANGO_ENV`` (the deployment gate that
    already forces ``DEBUG=False`` in production) *and* on a non-test settings
    module — NOT on ``DEBUG`` itself. Two independent reasons:

    * ``DEBUG`` is False in the test suite as well: pytest-django imports this
      module with ``DJANGO_ENV`` unset (``= production``) while requesting
      ``DEBUG=True``, so ``DEBUG`` resolves to False there. A ``DEBUG``-based
      gate would reject the suite's intentionally short fixtures.
    * ``DJANGO_ENV`` is the documented deployment switch: the dev overlay sets
      ``development`` (weak dev fallback tolerated), the shipped default is
      ``production`` (gate active).

    ``reqogniloom.settings_test`` is exempt because it is the test-only module
    (fixed test database, LocMemCache, eager Celery, ``DEBUG=True``) and cannot
    serve as a production configuration.
    """
    if django_env in _NON_PROD_ENVS:
        return False
    return settings_module.rsplit(".", 1)[-1] != "settings_test"


def _validate_secret_strength(key: str, value: str, *, enforce: bool) -> None:
    """Raise ``ImproperlyConfigured`` for a weak secret in a production context.

    Args:
        key: Environment variable name, used verbatim in the error message.
        value: The configured secret value.
        enforce: False in dev/test contexts — the check is a no-op then.

    Raises:
        ImproperlyConfigured: If ``enforce`` is set and the value is weak.
    """
    if not enforce or not _is_weak_secret(value):
        return
    raise ImproperlyConfigured(
        f"{key} is set to a weak or placeholder value (minimum {_SECRET_MIN_LENGTH} "
        f"characters, no CHANGE-ME/dev-secret/test-secret markers) in a production "
        f"deployment. This value is publicly known from .env.example/CI and would "
        f"undermine token signing, MFA challenges and workflow seals.\n"
        f"Run `bash scripts/setup.sh` or generate a value with:\n"
        f'  python -c "import secrets; print(secrets.token_urlsafe(64))"\n'
        f"For a non-production deployment set DJANGO_ENV=development|dev|local|test."
    )


def _resolve_allowed_hosts(
    *, override: str, hosts: list[str], django_env: str
) -> list[str]:
    """Resolve the effective ``ALLOWED_HOSTS`` list (#2145).

    Pure helper on purpose: the decision must be testable without re-importing
    Django settings (same reasoning as ``_is_weak_secret``).

    ``DJANGO_ALLOWED_HOSTS`` exists as a *separate* variable because Compose
    interpolation of ``ALLOWED_HOSTS`` always resolves the repo-root ``.env``
    value first — the dev overlay could not widen the list through it. When
    ``override`` carries entries they take precedence; otherwise the existing
    ``ALLOWED_HOSTS`` list is used. Empty/whitespace entries are dropped on both
    paths.

    A ``"*"`` entry under ``DJANGO_ENV=production`` is tolerated but warns via
    ``warnings.warn``: raising would break a dev box that is (legitimately)
    labelled ``production``, and Django's ``LOGGING`` is not configured yet at
    settings-import time, so a logger call would be swallowed.
    """
    override_entries = [entry.strip() for entry in override.split(",") if entry.strip()]
    effective = override_entries or [host.strip() for host in hosts if host.strip()]
    if "*" in effective and django_env == "production":
        source = "DJANGO_ALLOWED_HOSTS" if override_entries else "ALLOWED_HOSTS"
        warnings.warn(
            f"{source} contains '*' while DJANGO_ENV=production: every Host "
            "header is accepted. A wildcard is only intended for dev overlays "
            "and local access — set an explicit host list in production.",
            RuntimeWarning,
            stacklevel=2,
        )
    return effective


def _resolve_csrf_trusted_origins(*, override: str, origins: list[str]) -> list[str]:
    """Resolve the effective ``CSRF_TRUSTED_ORIGINS`` list (#2153).

    Pure helper on purpose: the decision must be testable without re-importing
    Django settings (same reasoning as ``_resolve_allowed_hosts``).

    ``DJANGO_CSRF_TRUSTED_ORIGINS`` exists as a *separate* variable for the same
    Compose-interpolation reason as ``DJANGO_ALLOWED_HOSTS``: an overlay entry
    ``CSRF_TRUSTED_ORIGINS: ${CSRF_TRUSTED_ORIGINS:-...}`` always resolves the
    repo-root ``.env`` value first, so the dev overlay can never widen the list
    through it — and a browser origin that is not listed gets
    ``CSRF Failed: Origin checking failed`` (403) on every state-changing request
    while GETs keep working. When ``override`` carries entries they take
    precedence; otherwise the existing ``CSRF_TRUSTED_ORIGINS`` list is used.
    Empty/whitespace entries are dropped on both paths and entries are trimmed;
    nothing else is rewritten, because an origin has to match the browser's
    ``Origin`` header exactly (scheme included).

    Dev-overlay only: the production base compose file
    (deploy/docker-compose.yml) never sets it and production must leave it
    unset, so the strict ``CSRF_TRUSTED_ORIGINS`` list remains the production
    default.
    """
    override_entries = [entry.strip() for entry in override.split(",") if entry.strip()]
    return override_entries or [origin.strip() for origin in origins if origin.strip()]


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# Security
# ---------------------------------------------------------------------------
SECRET_KEY: str = _get_required_secret("SECRET_KEY")

# Deployment environment gate (REQ-115 hardening). The safe default is
# "production": DEBUG can NEVER be True there, even if a misconfigured .env
# sets DEBUG=True. Only a deployment that explicitly opts into a non-production
# environment (DJANGO_ENV=development|dev|local|test) may honour DEBUG=True.
# This prevents an accidental prod DEBUG leak (verbose error pages, SQL, etc.).
DJANGO_ENV: str = config("DJANGO_ENV", default="production").strip().lower()
_NON_PROD_ENVS = {"development", "dev", "local", "test"}
_debug_requested: bool = config("DEBUG", default=False, cast=bool)
DEBUG: bool = _debug_requested and DJANGO_ENV in _NON_PROD_ENVS
# Weak-secret gate (audit finding #2), evaluated once at import. See
# ``_is_production_secret_context`` for why DJANGO_ENV — not DEBUG — decides and
# why the test settings module is exempt.
_SECRET_STRENGTH_ENFORCED: bool = _is_production_secret_context(
    DJANGO_ENV, os.environ.get("DJANGO_SETTINGS_MODULE", "")
)
_validate_secret_strength("SECRET_KEY", SECRET_KEY, enforce=_SECRET_STRENGTH_ENFORCED)
# Deliberately decoupled from DEBUG: some deployments run with DEBUG=False
# (the correct production default, REQ-115) but are only reachable over plain
# HTTP (e.g. an internal/sandbox IP with no TLS-terminating reverse proxy).
# Browsers silently drop a `Secure` cookie on such a connection, so the
# httpOnly access cookie would never round-trip. This lets those deployments
# opt out of `Secure` without disabling other DEBUG-driven behavior.
# SA-41: All cookie security settings follow the same pattern — environment-
# controlled with prod-safe defaults (not DEBUG, but overridable for local/HTTP dev).
AUTH_COOKIE_SECURE: bool = config("AUTH_COOKIE_SECURE", default=not DEBUG, cast=bool)
SESSION_COOKIE_SECURE: bool = config(
    "SESSION_COOKIE_SECURE", default=AUTH_COOKIE_SECURE, cast=bool
)
CSRF_COOKIE_SECURE: bool = config("CSRF_COOKIE_SECURE", default=AUTH_COOKIE_SECURE, cast=bool)
# TLS redirect and proxy headers. SECURE_SSL_REDIRECT defaults to False
# (opt-in). Set it to True ONLY if a TLS-terminating reverse proxy is in front
# (nginx, Traefik, HAProxy, etc.); otherwise every request redirects to https://
# where nothing is listening and deployment breaks. See .env.example for documentation.
# SECURE_PROXY_SSL_HEADER tells Django to trust the proxy's X-Forwarded-Proto.
# It is a separate trust decision from the redirect (#2518 H-253): a deployment
# can terminate TLS at the proxy (and even redirect there) without wanting
# Django's own redirect, yet request.is_secure() must still be correct for CSRF
# origin checks and secure-cookie handling. TRUST_X_FORWARDED_PROTO opts into
# that without the redirect; both inputs default off, so the header is never
# trusted unless explicitly configured (a forged X-Forwarded-Proto would
# otherwise bypass HTTPS checks, audit N3).
SECURE_SSL_REDIRECT: bool = config("SECURE_SSL_REDIRECT", default=False, cast=bool)
TRUST_X_FORWARDED_PROTO: bool = config(
    "TRUST_X_FORWARDED_PROTO", default=False, cast=bool
)
SECURE_PROXY_SSL_HEADER: tuple[str, str] | None = (
    ("HTTP_X_FORWARDED_PROTO", "https")
    if (SECURE_SSL_REDIRECT or TRUST_X_FORWARDED_PROTO)
    else None
)
# Host-header allowlist (REQ-115). ``DJANGO_ALLOWED_HOSTS`` is a separate,
# deliberately overlay-only variable: Docker Compose interpolation resolves the
# repo-root ``.env`` value of ``ALLOWED_HOSTS`` before an overlay can widen it,
# so the dev overlay needs a distinct name to accept the machine's LAN address
# (e.g. ``http://172.20.5.64:8001``), which cannot be known when ``.env`` is
# written. Precedence: non-empty ``DJANGO_ALLOWED_HOSTS`` wins, otherwise the
# ``ALLOWED_HOSTS`` list below is used. The production base compose file
# (deploy/docker-compose.yml) does not set ``DJANGO_ALLOWED_HOSTS``, so REQ-115's
# strict host list stays the production default. A ``*`` under
# ``DJANGO_ENV=production`` warns at process start (see ``_resolve_allowed_hosts``).
ALLOWED_HOSTS: list[str] = _resolve_allowed_hosts(
    override=config("DJANGO_ALLOWED_HOSTS", default=""),
    hosts=config("ALLOWED_HOSTS", default="localhost,127.0.0.1", cast=Csv()),
    django_env=DJANGO_ENV,
)

# ---------------------------------------------------------------------------
# APPEND_SLASH (CR-03 security fix)
# ---------------------------------------------------------------------------
# Django's default APPEND_SLASH=True makes CommonMiddleware try to redirect
# any unmatched non-slash URL to its slash-terminated counterpart. For
# unsafe methods (POST/PUT/PATCH) this is a double hazard:
#   1. With DEBUG=True, django.middleware.common.CommonMiddleware raises a
#      bare RuntimeError ("Django can't redirect to the slash URL while
#      maintaining POST data") which surfaces as an HTTP 500 rendered by
#      Django's technical debug page — a full settings/traceback disclosure
#      (CWE-489 / CWE-200), on top of DEBUG already being hard-failed in
#      production (see above).
#   2. With DEBUG=False no exception is raised, but the 301 redirect still
#      silently drops the POST body, and most HTTP clients downgrade the
#      method to GET on the redirected request — a confusing, unsafe
#      fallback rather than a clean error.
# Every route in this project (DRF's DefaultRouter, all explicit `path()`
# entries, admin, health, schema) is already defined WITH a trailing slash,
# so disabling APPEND_SLASH has no effect on correctly-formed requests: a
# non-slash URL now returns a plain, immediate 404 instead of attempting a
# lossy redirect.
APPEND_SLASH = False

# ---------------------------------------------------------------------------
# Field-level encryption key (REQ-081)
# ---------------------------------------------------------------------------
# Encrypts persistence.LlmSettings.api_key at rest (see persistence/encryption.py
# and persistence/migrations/0037_encrypt_llm_api_key.py). Fails fast at process
# start rather than lazily the first time a key is encrypted/decrypted — a
# missing key would otherwise surface as a confusing crash deep inside a
# request. There is no safe default: a key generated on the fly here would
# silently differ across processes/restarts and permanently orphan any
# ciphertext already stored under the real key.
try:
    FIELD_ENCRYPTION_KEY: str = config("FIELD_ENCRYPTION_KEY")
except UndefinedValueError as exc:
    raise ImproperlyConfigured(
        "FIELD_ENCRYPTION_KEY is not set. Generate one with:\n"
        '  python3 -c "from cryptography.fernet import Fernet; '
        'print(Fernet.generate_key().decode())"\n'
        "and set it as the FIELD_ENCRYPTION_KEY environment variable "
        "(see .env.example)."
    ) from exc

# ---------------------------------------------------------------------------
# CORS (REQ-081)
# ---------------------------------------------------------------------------
# The middleware (corsheaders.middleware.CorsMiddleware, see MIDDLEWARE) is
# what actually turns these values into response headers; without it the
# settings below are inert configuration (issue #2339).
from corsheaders.defaults import default_headers  # noqa: E402  # local to the CORS block

# SECURITY: Reflecting an arbitrary Origin together with
# Access-Control-Allow-Credentials: true lets any site issue credentialed
# cross-origin requests. Restrict allowed origins to an explicit allowlist
# sourced from the environment instead of using a wildcard. Deliberately not
# env-configurable: a single deployment-wide switch would turn the allowlist
# into a wildcard everywhere.
CORS_ALLOW_ALL_ORIGINS: bool = False


def _validate_cors_origins(origins: list[str]) -> list[str]:
    """Reject '*'/'null' and non-origin entries; return stripped origins (REQ-081).

    ``*`` is the wildcard. ``null`` is the Origin a sandboxed iframe or a
    ``file://`` page sends — reflecting it would let exactly those opaque
    contexts read credentialed responses, which is the hole the allowlist
    exists to close. Both are refused at startup instead of silently
    weakening every cross-origin response.

    Entries are also stripped and must be a bare Origin
    (``scheme://host[:port]``): a browser never sends a trailing slash or a
    path, so ``http://localhost:5173/`` would compare unequal to every real
    Origin and be silently inert.
    """
    cleaned = [o.strip() for o in origins]
    bad = sorted({o for o in cleaned if o.lower() in {"*", "null"}})
    if bad:
        raise ImproperlyConfigured(
            f"CORS_ALLOWED_ORIGINS must not contain {bad}: configure exact origins."
        )
    with_path = sorted({o for o in cleaned if "/" in o.split("://", 1)[-1]})
    if with_path:
        raise ImproperlyConfigured(
            "CORS_ALLOWED_ORIGINS entries must be scheme://host[:port] without a "
            f"path or trailing slash: {with_path}"
        )
    return cleaned


CORS_ALLOWED_ORIGINS: list[str] = _validate_cors_origins(
    config(
        "CORS_ALLOWED_ORIGINS",
        default="http://localhost:3000,http://localhost:5173",
        cast=Csv(),
    )
)
CORS_ALLOW_CREDENTIALS: bool = True
# The browser sends these on a real cross-origin request, so the preflight has
# to allow them: the framework defaults (content-type, authorization,
# x-csrftoken, ...) plus the project-specific ones below.
#   x-api-key       - REST API-key auth (the header the MCP/API clients send)
#   if-match        - optimistic locking (ETag preconditions)
#   idempotency-key - idempotent import/retry of state-changing requests
CORS_ALLOW_HEADERS: list[str] = [
    *default_headers,
    "x-api-key",
    "if-match",
    "idempotency-key",
]
# GH-868: an ``ETag`` is only usable by a browser when the header is exposed to
# cross-origin scripts; without this entry a direct :8001 API call from the SPA
# origin can *send* ``If-Match`` but never *read* the tag it should echo back.
# (Same-origin deployments — including the Vite dev proxy that fronts /api — do
# not need it, but relying on that would make the feature work by accident.)
#
# ``Mcp-Session-Id`` belongs here for the same reason: Streamable HTTP clients
# take the session id from that response header and present it on every
# follow-up request. A cross-origin browser client cannot send a header it is
# not allowed to read, so without exposing it the session would appear to mint
# but could never be resumed from the SPA origin. Native (non-browser) MCP
# clients read response headers unrestricted and are unaffected either way.
#
# ``Content-Disposition`` (export/import downloads) and ``Retry-After``
# (throttling) are read by the SPA, so they are exposed as well.
CORS_EXPOSE_HEADERS: list[str] = [
    "ETag",
    "Mcp-Session-Id",
    "Content-Disposition",
    "Retry-After",
]
# Only /api/ goes through the middleware. /mcp/ and the deprecated
# /api/v1/mcp/ alias keep the hand-rolled helper in mcp_server/views.py: one
# writer per response, otherwise both would add the same headers twice.
CORS_URLS_REGEX: str = r"^/api/(?!v1/mcp(?:/|$)).*$"

# ---------------------------------------------------------------------------
# CSRF (REQ-138)
# ---------------------------------------------------------------------------
# The cookie-based session auth path enforces Django's CSRF origin check.
# Browser SPA origins (Vite dev server, production frontend) must be listed
# here or all state-changing requests (POST/PATCH/PUT/DELETE) fail with 403
# ``CSRF Failed: Origin checking failed`` — while GETs silently succeed, which
# is why a missing origin hides during a read-only smoke test (#2153).
#
# ``DJANGO_CSRF_TRUSTED_ORIGINS`` is a separate, deliberately overlay-only
# variable. Docker Compose interpolation of ``CSRF_TRUSTED_ORIGINS`` resolves
# the repo-root ``.env`` value before an overlay can widen it (the repo ``.env``
# narrows the list to ``http://localhost:5173``), so the dev overlay needs a
# distinct name to trust the origins a dev browser actually uses
# (``http://127.0.0.1:5173``, a LAN address such as ``http://172.20.5.64:5173``)
# — addresses that cannot be known when ``.env`` is written. Precedence: a
# non-empty ``DJANGO_CSRF_TRUSTED_ORIGINS`` wins (see
# ``_resolve_csrf_trusted_origins``), otherwise the ``CSRF_TRUSTED_ORIGINS``
# list below applies. The production base compose file does not set it and
# production must leave it unset, so the strict list stays the production
# default (REQ-138).
CSRF_TRUSTED_ORIGINS: list[str] = _resolve_csrf_trusted_origins(
    override=config("DJANGO_CSRF_TRUSTED_ORIGINS", default=""),
    origins=config(
        "CSRF_TRUSTED_ORIGINS",
        default=(
            "http://localhost:5173,http://127.0.0.1:5173,"
            "http://localhost:3000,http://127.0.0.1:3000"
        ),
        cast=Csv(),
    ),
)

# ---------------------------------------------------------------------------
# Installed Applications
# ---------------------------------------------------------------------------
DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Required since Django 6.0 by the new `postgres.E005` system check
    # (django/contrib/postgres/utils.py::CheckPostgresInstalledMixin, which
    # does not exist in 5.2): any Index/Constraint deriving from
    # `django.contrib.postgres` now errors unless this app is installed.
    # pgvector's HnswIndex subclasses PostgresIndex, so the five models
    # carrying one (persistence.Requirement/TraceLink, memory.MemoryEntry,
    # icd.Icd) failed `manage.py check` on 6.1.
    # Safe to add: the app declares no models and ships no migrations
    # directory, so it creates no tables and no migration is generated — the
    # RLS/multi-tenancy surface is untouched. Its `ready()` only registers
    # psycopg range/hstore type handlers on `connection_created` plus the
    # `unaccent`/`search`/`trigram_*` lookups; this project registers no
    # `connection_created` receiver and no custom lookups, so there is nothing
    # to collide with.
    "django.contrib.postgres",
]

THIRD_PARTY_APPS = [
    # REQ-081 / #2339: django-cors-headers ships the CorsMiddleware below.
    "corsheaders",
    "rest_framework",
    "drf_spectacular",
    "django_celery_beat",
]

# ReqFlow L2 system apps — one per ARCH-L1 subsystem.
# See backend/README.md for the ARCH-L1 → app-name mapping.
REQFLOW_APPS = [
    "persistence",         # ARCH-L1-010 PersistenceLayer
    "auth_tenancy",        # ARCH-L1-011 AuthAndTenancy (ADR-03 Tenant-Isolation hook)
    "presets",             # ARCH-L1-008 PresetConfigEngine (ADR-04 Configurable Rigor)
    "audit",               # ARCH-L1-012 AuditLog
    "llm_adapter",         # ARCH-L1-009 LlmAdapter (ADR-02 Provider Abstraction)
    "traceability",        # ARCH-L1-007 TraceabilityEngine
    "workflow",            # ARCH-L1-005 WorkflowEngine (ADR-06 Configurable Lifecycle)
    "link_types",          # LinkTypeCatalog — configurable trace-link semantics
    "attribute_definitions",  # AttributeDefinition system object (Layer 1)
    "baseline",            # ARCH-L1-006 BaselineService (ADR-07 Multi-scope Baselines)
    "application",         # ARCH-L1-004 ApplicationService (domain facade)
    "rest_api",            # ARCH-L1-002 RestApiAdapter
    "mcp_server",          # ARCH-L1-003 McpServer (ADR-01 Dual-Interface, Single Domain-Core)
    "diagram",             # ARCH-L1-013 DiagramService
    "icd",                 # ARCH-L1-014 IcdManagement
    "context_graph",       # Workspace Context Graph — derived soft-edge layer (Issue #377)
    "memory",              # AI Long-Term Memory — Workspace + Tenant-global (Spec 2026-08-24)
    "se_metrics",          # ARCH-L1-015 SeMetrics
    "resilience",          # ARCH-L1-016 ResilienceOrchestrator
    "admin_ops",           # AdminOps — Disaster Recovery foundation (REQ-L1-046)
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + REQFLOW_APPS

# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # SA-40: WhiteNoise serves /static/ from Django without requiring nginx config.
    # Must sit after SecurityMiddleware, before other middleware.
    "whitenoise.middleware.WhiteNoiseMiddleware",
    # M3: Request-ID correlation for structured logging.
    # Moved here (right after WhiteNoise) to capture Request-ID on ALL responses,
    # including early 401/403/CSRF short-circuits — the responses we most need
    # to trace. Injects a UUID per request into X-Request-ID response header and
    # thread-local context so log messages carry the ID for tracing (SA-46).
    "reqogniloom.middleware.RequestIdMiddleware",
    # REQ-081 / #2339: the CORS middleware must sit above authentication (and
    # Session/Common/CSRF) so a credential-less preflight is answered here and
    # never reaches DRF auth, which would reject it with 401 before the browser
    # ever learns whether the real request may proceed. RequestId stays above
    # it so preflight responses keep their X-Request-ID; CORS_URLS_REGEX limits
    # the middleware to /api/ anyway (/mcp/ keeps mcp_server/views.py's helper).
    "corsheaders.middleware.CorsMiddleware",
    # #2087: a NUL byte in a query parameter must be a JSON 400, not a
    # database-level 500. Placed after RequestId so the envelope carries the id.
    "reqogniloom.middleware.NulByteRejectionMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    # #36: activates request.LANGUAGE_CODE from the Accept-Language header
    # (or the "django_language" session/cookie value) so translatable
    # strings — Django's own and the ones DRF ships (gettext_lazy on
    # serializer/field error messages) — render in the requester's
    # language. Must sit between SessionMiddleware and CommonMiddleware
    # per Django's LocaleMiddleware placement requirement.
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Plan A T-A1-5 / ADR-024 AC-6: reports which memory reached an AI prompt
    # as an additive ``memory_injected`` key on 2xx dict responses. Placed
    # right after AuthenticationMiddleware so the caller identity is resolved
    # before anything downstream consults memory; ``process_template_response``
    # runs before DRF renders ``Response.data``, so the key reaches the wire.
    "memory.middleware.MemoryInjectionLedgerMiddleware",
    # SPEC-reaction-rules 6.4 / AC-18: clears the reaction-rule warning bucket
    # per request and adds the write-only ``warnings`` key to 2xx dict
    # responses (ViewSets and plain APIViews alike) before DRF renders them.
    "rest_api.warning_middleware.WriteWarningEnvelopeMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # SEC-008 (#75): adds Content-Security-Policy (no django-csp dependency
    # needed, Django 4.2 has no built-in CSP support yet).
    "reqogniloom.security_middleware.ContentSecurityPolicyMiddleware",
    # fix #104: teardown backstop for the tenant context set during DRF
    # authentication (auth_tenancy.rest.AuthTenancyAuthentication). Without
    # this, TenantContext.tenant_id and the PG session variable
    # app.current_tenant stay active on the worker thread after the request,
    # leaking into the next unauthenticated code path on the same thread.
    "auth_tenancy.middleware.AuthTenancyMiddleware",
    # #1166: return the JSON error envelope with HTTP 503 for /api/ requests
    # that fail because PostgreSQL has no free connection slots, instead of
    # letting the raw OperationalError become Django's HTML 500. Placed last
    # so its ``process_exception`` hook (called innermost-first) sees the
    # exception before Django converts it to a response. DRF views are already
    # covered by the exception handler in REST_FRAMEWORK; this covers the
    # plain-Django /api/ views as well.
    "reqogniloom.middleware.DatabaseUnavailableMiddleware",
]

# ---------------------------------------------------------------------------
# HSTS / Content-Security-Policy (SEC-008, #75)
# ---------------------------------------------------------------------------
# HSTS only makes sense once a deployment is actually reachable over HTTPS
# (a TLS-terminating reverse proxy in front of this app). Gated the same way
# AUTH_COOKIE_SECURE is: on by default in production, overridable per env.
SECURE_HSTS_SECONDS: int = config("SECURE_HSTS_SECONDS", default=0 if DEBUG else 31536000, cast=int)
SECURE_HSTS_INCLUDE_SUBDOMAINS: bool = config(
    "SECURE_HSTS_INCLUDE_SUBDOMAINS", default=not DEBUG, cast=bool
)
SECURE_HSTS_PRELOAD: bool = config("SECURE_HSTS_PRELOAD", default=not DEBUG, cast=bool)
# Restrictive default CSP for an API-only backend (no page rendering, no
# inline scripts expected). Override via env if a frontend origin needs to
# be added later.
CSP_POLICY: str = config(
    "CSP_POLICY",
    default="default-src 'self'; frame-ancestors 'none'; base-uri 'self'",
)
# Plan P1.1 (2026-11-25 REST/MCP review): escalate the production-configuration
# WARNINGS of ``reqogniloom.checks`` (W010-W014: non-Secure cookie flags,
# localhost in the CORS/CSRF allowlist, a trivial SYSTEM_ADMIN_PASSWORD,
# missing HTTPS redirect/HSTS, and an empty CSP_POLICY) to ERRORS
# (E010-E014).
#
# DEFAULT FALSE, deliberately. The bundled Compose stack supports production
# mode without TLS termination (see the AUTH_COOKIE_SECURE comment above), so a
# True default would abort ``migrate`` on a configuration that is intentionally
# supported. Enable it for hardened deployments and CI.
SECURITY_STRICT_PRODUCTION_CHECKS: bool = config(
    "SECURITY_STRICT_PRODUCTION_CHECKS", default=False, cast=bool
)

# ---------------------------------------------------------------------------
# URL Configuration
# ---------------------------------------------------------------------------
ROOT_URLCONF = "reqogniloom.urls"

# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        # #1308 (WP E3.5): the admin login form carries a second-factor field,
        # which requires overriding Django's ``admin/login.html``. With
        # ``APP_DIRS`` alone that is impossible: ``django.contrib.admin`` is the
        # first entry in INSTALLED_APPS, so its copy of the template always wins.
        # DIRS is searched BEFORE the app directories, so listing this one app
        # template dir makes exactly one override effective — nothing else lives
        # there, so no other admin/Django template is shadowed.
        "DIRS": [BASE_DIR / "auth_tenancy" / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# ---------------------------------------------------------------------------
# WSGI / ASGI
# ---------------------------------------------------------------------------
WSGI_APPLICATION = "reqogniloom.wsgi.application"
ASGI_APPLICATION = "reqogniloom.asgi.application"

# ---------------------------------------------------------------------------
# Staged RLS enforcement flags (issue #1136) — DEFAULT OFF.
#
# The pre-auth tables (``at_api_key`` / ``at_user_role``) and the four
# worker-owned ``as_*`` tables now carry GUC-guarded, permissive RLS policies
# (auth_tenancy/0017, application/0032). Enforcement stays OFF unless the
# matching flag is set: the policy predicate is
# ``current_setting('<guc>', true) IS DISTINCT FROM 'on' OR tenant_id = ...``,
# so an unset GUC is fully permissive and every existing code path is
# unchanged. Flipping a flag to True is what arms the tenant predicate.
#
# These live *above* DATABASES on purpose: there is exactly ONE place that
# builds the app-role connection OPTIONS (``_build_pg_options`` below), and it
# must be able to read the flags at import time. A second code path overriding
# OPTIONS would silently drop the GUC the flag promises; that drift is exactly
# what the ``persistence.E001`` system check (``persistence/checks.py``,
# AC-25) fails on. See docs/audit/2026-10/1136-rls-coverage-spec.md (IC-3).
# ---------------------------------------------------------------------------
RLS_AS_ENFORCED: bool = config("RLS_AS_ENFORCED", default=False, cast=bool)
RLS_PREAUTH_ENFORCED: bool = config("RLS_PREAUTH_ENFORCED", default=False, cast=bool)


def _build_pg_options() -> str:
    """Return the app-role libpq ``options`` string (single source of truth).

    Combines the pre-existing ``statement_timeout`` with the staged-RLS GUCs.
    A ``-c app.rls_*_enforced=on`` clause is added **only** when the matching
    flag is True, so the DEFAULT-OFF ship changes no connection behaviour.
    """
    parts = [
        f"-c statement_timeout={config('DB_STATEMENT_TIMEOUT_MS', default=30000, cast=int)}"
    ]
    if RLS_AS_ENFORCED:
        parts.append("-c app.rls_as_enforced=on")
    if RLS_PREAUTH_ENFORCED:
        parts.append("-c app.rls_preauth_enforced=on")
    return " ".join(parts)


# ---------------------------------------------------------------------------
# Database — ARCH-L1-010 PersistenceLayer
# PostgreSQL via Django ORM. Tenant-Isolation via Custom Manager (ADR-03).
# ---------------------------------------------------------------------------
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": config("DB_NAME", default="reqogniloom"),
        # fix #109: default to the least-privilege app role (commit
        # 0eb36ee2), not the Postgres superuser — RLS is bypassed for
        # superusers (see .env.example), so a missing DB_USER must not
        # silently grant a superuser connection.
        "USER": config("DB_USER", default="reqogniloom_app"),
        # fix #109: no default — a misconfigured deployment must fail fast
        # rather than silently start with the password documented in
        # .env.example (like SECRET_KEY/AUTH_JWT_SECRET already do).
        "PASSWORD": _get_required_secret("DB_PASSWORD"),
        "HOST": config("DB_HOST", default="postgres"),
        "PORT": config("DB_PORT", default="5432"),
        # #1166 — DEFAULT 0, not 60. Under ASGI, Django runs each request's
        # sync stack in a thread-sensitive executor created per request
        # (asgiref ThreadSensitiveContext; django/core/handlers/asgi.py), and a
        # Django DB connection is thread-local. With CONN_MAX_AGE > 0 the
        # connection created in that short-lived thread is NOT closed at
        # request_finished (it is younger than the max age), so every finished
        # request leaves a PostgreSQL backend open until garbage collection —
        # a steady leak that exhausted the ~97 non-superuser slots after a
        # ~180-request burst (#1166). CONN_MAX_AGE = 0 makes Django close the
        # connection at the end of each request, so the number of live backends
        # is bounded by the number of *concurrently executing* requests, which
        # the gunicorn worker additionally caps (see reqogniloom/worker.py and
        # DEPLOY: BACKEND_THREADS).
        #
        # Trade-off: a non-zero value does remove per-request connect overhead,
        # but it is only safe with a connection pooler in front of PostgreSQL
        # (PgBouncer, or an in-process pool). Without one, keep it 0. Still
        # environment-overridable for operators who add such a pooler.
        "CONN_MAX_AGE": config("DB_CONN_MAX_AGE", default=0, cast=int),
        # M2: Detect and transparently refresh stale connections after PG restart
        # or network disruption (e.g., PgBouncer reconnect). Without this, requests
        # on a recycled connection that PG no longer recognizes fail with "connection lost".
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": {
            "connect_timeout": 10,  # seconds
            # M1: statement_timeout (milliseconds) prevents long-running queries
            # (especially index-building migrations on large prod DBs) from blocking
            # indefinitely. Made env-configurable: DB_STATEMENT_TIMEOUT_MS (default 30000).
            # Migrations set this to 0 via environment override (docker-compose.yml)
            # to allow unbounded schema work; CONN_HEALTH_CHECKS is unaffected.
            #
            # Issue #1136: statement_timeout and the staged-RLS GUCs are built by
            # the single ``_build_pg_options`` helper (see above) so no second
            # code path can drop the GUC that RLS_*_ENFORCED promises. The
            # ``persistence.E001`` system check enforces flag <-> OPTIONS parity.
            "options": _build_pg_options(),
        },
    }
}

# ---------------------------------------------------------------------------
# Password validation
# ---------------------------------------------------------------------------
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ---------------------------------------------------------------------------
# Internationalization
# ---------------------------------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# #36: restrict LocaleMiddleware's Accept-Language negotiation to the two
# languages the frontend actually offers (see frontend/src/i18n/index.ts).
# Without this, Django's default LANGUAGES list (70+ locales) could match an
# unsupported but related tag (e.g. "de-CH") to a locale we never ship
# translations for, instead of falling back to LANGUAGE_CODE.
LANGUAGES = [
    ("en", "English"),
    ("de", "Deutsch"),
]

# ---------------------------------------------------------------------------
# Coverage report target (#2331)
# ---------------------------------------------------------------------------
# Fallback traffic-light target for the requirement coverage report, as a 0…1
# ratio. A workspace overrides it through its threshold configuration
# (``WorkspaceThresholdConfig.traceability_coverage_min``, stored as a 0…100
# percentage); this constant applies when it has none. ``warn`` starts at half
# the target, ``critical`` below that.
COVERAGE_TARGET_RATIO = 0.8

# ---------------------------------------------------------------------------
# Static files (SA-40: WhiteNoise)
# ---------------------------------------------------------------------------
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"


def _staticfiles_storage_backend() -> str:
    """Resolve ``STORAGES['staticfiles']`` from the environment (issue #2309).

    The DRF Browsable API renders ``rest_framework/css/*`` through Django's
    ``{% static %}`` tag. Under ``ManifestStaticFilesStorage`` every lookup goes
    through the ``staticfiles.json`` manifest that ``collectstatic`` writes; if
    that manifest is missing, response rendering raises
    ``ValueError: Missing staticfiles manifest entry for
    'rest_framework/css/bootstrap.min.css'`` and the request becomes a 500.

    The dev compose overlay bind-mounts ``./backend:/app``
    (deploy/docker-compose.override.yml), which hides the image's baked
    ``/app/staticfiles/`` directory — and with it the manifest. The same image
    without the mount serves the Browsable API with 200 (release images and
    production do `collectstatic` at build time), so this is a dev-mount
    artefact rather than a defect in the API.

    The manifest backend therefore stays the DEFAULT: production, release images
    and the base compose file set nothing here and are byte-identical to the
    previous unconditional value. Only an explicit
    ``STATICFILES_USE_MANIFEST=False`` selects the plain storage.

    Deliberately env-driven rather than ``if DEBUG:`` — the affected dev stack
    runs with ``DEBUG=False`` (the repo-root ``.env`` sets it), so a DEBUG switch
    would not cover the observed case.

    Returns:
        The dotted path of the staticfiles storage backend.
    """
    if config("STATICFILES_USE_MANIFEST", default=True, cast=bool):
        return "whitenoise.storage.CompressedManifestStaticFilesStorage"
    return "django.contrib.staticfiles.storage.StaticFilesStorage"


# SA-40: WhiteNoise serves static files with compression and manifest versioning.
# CompressedManifestStaticFilesStorage compresses on collectstatic, then
# WhiteNoise serves the compressed versions directly.
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": _staticfiles_storage_backend(),
    },
}

# ---------------------------------------------------------------------------
# Auth user model — use the persistence-layer User (REQ-L1-010).
# This lets Django admin, session auth and DRF SessionAuthentication work
# with the same user table that the ReqFlow API authenticates against.
# ---------------------------------------------------------------------------
AUTH_USER_MODEL = "persistence.User"

# ---------------------------------------------------------------------------
# Default primary key type
# ---------------------------------------------------------------------------
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------------------
# API rate limiting (GitHub #269) — every rate is operator-configurable.
#
# Each value uses DRF's "<count>/<period>" syntax (second|minute|hour|day, or
# their s/m/h/d abbreviations). Setting a variable to an EMPTY string disables
# that throttle entirely — useful for a load test or an air-gapped single-user
# deployment, and the reason the values are read as plain strings rather than
# parsed here.
#
# Defaults are environment-aware: non-prod (dev/test/CI) gets very high ceilings
# because the e2e suite legitimately logs in and paginates hundreds of times per
# run, and a 429 there is a flaky test rather than a caught attack.
# ---------------------------------------------------------------------------
_IS_NON_PROD = DJANGO_ENV in _NON_PROD_ENVS


def _throttle_rate(name: str, *, prod: str, non_prod: str) -> str:
    """Read a throttle rate from the environment with an env-aware default."""
    return config(name, default=non_prod if _IS_NON_PROD else prod).strip()


# Generic ceiling for authenticated callers (#269 finding 1). 600/min ~= 10 rps
# sustained per user, far above interactive UI usage (a dashboard load is a
# couple of dozen requests) but low enough to make bulk scraping impractical.
API_RATE_LIMIT_USER: str = _throttle_rate(
    "API_RATE_LIMIT_USER", prod="600/min", non_prod="20000/min"
)
# Unauthenticated callers only reach genuinely public endpoints (schema,
# health), so they need far less headroom.
API_RATE_LIMIT_ANON: str = _throttle_rate(
    "API_RATE_LIMIT_ANON", prod="120/min", non_prod="20000/min"
)
# #72/#269: FAILED logins per (client IP, username) pair.
LOGIN_THROTTLE_RATE: str = _throttle_rate(
    "LOGIN_THROTTLE_RATE", prod="10/min", non_prod="1000/min"
)
# #269: FAILED logins per client IP across all usernames (anti credential
# spraying). Must stay clearly above LOGIN_THROTTLE_RATE, otherwise it
# reintroduces the per-IP lockout this issue is about.
LOGIN_IP_THROTTLE_RATE: str = _throttle_rate(
    "LOGIN_IP_THROTTLE_RATE", prod="60/min", non_prod="5000/min"
)
# #135: the unauthenticated refresh endpoint.
REFRESH_THROTTLE_RATE: str = _throttle_rate(
    "REFRESH_THROTTLE_RATE", prod="30/min", non_prod="1000/min"
)
# SYSTEMAUDIT-2026-08-27 finding A: the /mcp/* endpoints are plain Django views,
# so DEFAULT_THROTTLE_CLASSES above never reached them and they accepted an
# unbounded rate. Enforced by mcp_server.throttling on the same cache backend.
#
# Per API key (or, on /mcp/messages/, per SSE session). 240/min = 4 rps
# sustained for a single credential. An MCP client that drives tools
# conversationally issues a call every few seconds, and even a scripted bulk
# import stays far below this; an LLM-backed tool takes seconds per call and
# can never approach it. Deliberately below API_RATE_LIMIT_USER (600/min)
# because an MCP call is on average far more expensive than a REST read.
MCP_RATE_LIMIT_KEY: str = _throttle_rate(
    "MCP_RATE_LIMIT_KEY", prod="240/min", non_prod="20000/min"
)
# Per client IP across all credentials, including requests presenting none.
# Bounds an unauthenticated flood against the SSE handshake (each one would
# otherwise allocate a Redis binding and a streaming connection). Must stay
# clearly above MCP_RATE_LIMIT_KEY: NUM_PROXIES is unset, so behind a proxy
# that drops X-Forwarded-For every caller shares this one bucket, and a tight
# value would become a self-inflicted outage — the same per-IP lockout trap
# #269 finding 2 documents for the login endpoint.
MCP_RATE_LIMIT_IP: str = _throttle_rate(
    "MCP_RATE_LIMIT_IP", prod="1200/min", non_prod="20000/min"
)
# Plan B B5-T3 (#378): the LLM-backed quality assessment runs one paid
# completion per request, so it gets its own ceiling on top of the generic
# ``user`` throttle. Deliberately NOT routed through ``_throttle_rate``'s
# "empty disables it" convention: an empty or missing value means the 60/hour
# default, never unlimited (KA-B-10) — an unthrottled LLM endpoint is a cost
# incident, not a load-test switch.
QUALITY_ASSESS_RATE: str = config(
    "QUALITY_ASSESS_RATE", default="60/hour"
).strip()

# ---------------------------------------------------------------------------
# Issue #1792 — on-demand AI summary of ONE artifact plus its trace neighbours
# (spec: docs/superpowers/specs/2026-11-14-ai-artifact-summaries-design.md).
#
# Off by default (spec §9/E2): the feature spends a paid completion per call,
# so a deployment opts in. The flag produces a *reason*, not an error — with it
# off the route still answers 200 with ``degraded_reason="disabled"`` so a
# client can render "feature off" instead of "nothing linked" (spec §9/E11).
# ---------------------------------------------------------------------------
ARTIFACT_SUMMARY_ENABLED: bool = config(
    "ARTIFACT_SUMMARY_ENABLED", default=False, cast=bool
)
#: Like ``QUALITY_ASSESS_RATE``: this endpoint runs one paid completion per
#: request, so an empty/missing value means the 60/hour default, never
#: unlimited (an unthrottled LLM endpoint is a cost incident, not a switch).
ARTIFACT_SUMMARY_RATE: str = config(
    "ARTIFACT_SUMMARY_RATE", default="60/hour"
).strip()
#: Hard caps on the prompt payload (spec §5.2/§9/E3). They hold for every
#: trace depth: the summary must stay bounded regardless of graph size.
SUMMARY_MAX_NEIGHBOURS: int = config("SUMMARY_MAX_NEIGHBOURS", default=20, cast=int)
SUMMARY_MAX_CHARS_PER_NEIGHBOR: int = config(
    "SUMMARY_MAX_CHARS_PER_NEIGHBOR", default=300, cast=int
)
#: Cap on the focus artifact's own text inside the prompt (1500 characters).
SUMMARY_MAX_CHARS_PER_SECTION: int = config(
    "SUMMARY_MAX_CHARS_PER_SECTION", default=1500, cast=int
)
#: Upper bound for one synchronous summary call (spec §5.7). Sits below the
#: generic ``LLM_SYNC_TIMEOUT`` so a hanging provider cannot pin a worker.
SUMMARY_SYNC_TIMEOUT_SECONDS: int = config(
    "SUMMARY_SYNC_TIMEOUT_SECONDS", default=20, cast=int
)
#: Cache TTL for a genuine provider answer (1 h, like the other free-form AI
#: flows). Mock/placeholder answers are never cached (spec §5.4).
SUMMARY_CACHE_TTL_SECONDS: int = config(
    "SUMMARY_CACHE_TTL_SECONDS", default=3600, cast=int
)
#: Minimum gap a second, *concurrent* generation of the same artifact has to
#: respect: the in-flight marker is set before the provider call and removed in
#: a ``finally``, so a "refresh" storm on one artifact cannot spend two calls at
#: once (pattern ``QUALITY_AUTO_ASSESS_MIN_INTERVAL_SECONDS``). The periodic
#: sweep in #1793 reuses the same setting as its real minimum interval.
ARTIFACT_SUMMARY_MIN_INTERVAL_SECONDS: int = config(
    "ARTIFACT_SUMMARY_MIN_INTERVAL_SECONDS", default=3600, cast=int
)

# ---------------------------------------------------------------------------
# Issue #1793 — periodic per-artifact-type summaries per workspace (S5, spec §6).
#
# Two independent switches (decided 2026-11-15): the periodic sweep hangs on
# ``ARTIFACT_SUMMARY_SWEEP_ENABLED`` *and* the per-workspace interval, the
# on-demand path above keeps reading ``ARTIFACT_SUMMARY_ENABLED``. Reading a
# stored summary needs no switch.
# ---------------------------------------------------------------------------
#: Periodic sweep master switch (default off — every run is a paid completion).
ARTIFACT_SUMMARY_SWEEP_ENABLED: bool = config(
    "ARTIFACT_SUMMARY_SWEEP_ENABLED", default=False, cast=bool
)
#: Beat cadence for the tick that only *selects* due (workspace, type) scopes.
#: The effective lower bound is ``ARTIFACT_SUMMARY_MIN_INTERVAL_MINUTES``.
ARTIFACT_SUMMARY_TICK_MINUTES: int = config(
    "ARTIFACT_SUMMARY_TICK_MINUTES", default=60, cast=int
)
#: Global fallback cadence when a workspace has no explicit interval.
ARTIFACT_SUMMARY_INTERVAL_MINUTES: int = config(
    "ARTIFACT_SUMMARY_INTERVAL_MINUTES", default=1440, cast=int
)
#: Lower bound for any interval (tick and workspace alike). Smaller values are
#: clamped, never rejected (spec §9/E6).
ARTIFACT_SUMMARY_MIN_INTERVAL_MINUTES: int = config(
    "ARTIFACT_SUMMARY_MIN_INTERVAL_MINUTES", default=60, cast=int
)
#: Global ceiling of type scopes per tenant run (spec §6.4). Not configurable
#: per workspace — otherwise the cap would be meaningless.
ARTIFACT_SUMMARY_SWEEP_BATCH: int = config(
    "ARTIFACT_SUMMARY_SWEEP_BATCH", default=25, cast=int
)
#: Agent API key (``principal_type=agent``) the sweep writes under. Without an
#: active key nothing runs (spec §6.4, pattern ``QUALITY_AUTO_ASSESS_*``).
ARTIFACT_SUMMARY_AGENT_KEY_ID: str = config(
    "ARTIFACT_SUMMARY_AGENT_KEY_ID", default=""
).strip()
#: Day budget for summaries only, independent of ``TENANT_TOKEN_LIMIT_PER_DAY``
#: (spec §9/E8). ``0``/empty = off.
SUMMARY_DAILY_TOKEN_LIMIT: int = config(
    "SUMMARY_DAILY_TOKEN_LIMIT", default=200_000, cast=int
)


# Issue #1578: automatic quality assessment. Off by default because every run
# is a paid completion. The feature needs an agent API key per tenant
# (principal_type=agent); without it nothing runs, so an automatic assessment
# can never be written under a real user's identity.
QUALITY_AUTO_ASSESS_ENABLED: bool = config(
    "QUALITY_AUTO_ASSESS_ENABLED", default=False, cast=bool
)
QUALITY_AUTO_ASSESS_AGENT_KEY_ID: str = config(
    "QUALITY_AUTO_ASSESS_AGENT_KEY_ID", default=""
).strip()
#: Minimum gap between two automatic assessments of the same artefact.
QUALITY_AUTO_ASSESS_MIN_INTERVAL_SECONDS: int = config(
    "QUALITY_AUTO_ASSESS_MIN_INTERVAL_SECONDS", default=3600, cast=int
)
#: Sweep cadence and per-run ceiling (oldest assessment first).
QUALITY_AUTO_ASSESS_INTERVAL_MINUTES: int = config(
    "QUALITY_AUTO_ASSESS_INTERVAL_MINUTES", default=1440, cast=int
)
QUALITY_AUTO_ASSESS_SWEEP_BATCH: int = config(
    "QUALITY_AUTO_ASSESS_SWEEP_BATCH", default=50, cast=int
)
# ---------------------------------------------------------------------------
# Change-impact analysis — async execution, watchdog and scheduled scan (S4.8/S4.12)
# ---------------------------------------------------------------------------
# A run that has not reached a terminal status within this window is marked
# ``failed`` with ``error="timeout"`` by the watchdog. The graph walk is bounded
# by the policy node cap, so this is a safety margin, not a budget.
CHANGE_IMPACT_WATCHDOG_TIMEOUT_MINUTES: int = config(
    "CHANGE_IMPACT_WATCHDOG_TIMEOUT_MINUTES", default=15, cast=int
)
#: Beat cadence of the watchdog sweep.
CHANGE_IMPACT_WATCHDOG_TICK_MINUTES: int = config(
    "CHANGE_IMPACT_WATCHDOG_TICK_MINUTES", default=5, cast=int
)
#: Beat cadence of the scheduled-scan tick. The *per-workspace* cadence
#: (``change_impact.schedule_interval_hours``) is evaluated inside the task, so
#: this is only how often beat asks "is any workspace due?".
CHANGE_IMPACT_SCHEDULE_TICK_MINUTES: int = config(
    "CHANGE_IMPACT_SCHEDULE_TICK_MINUTES", default=5, cast=int
)
#: Agent API key (``principal_type=agent``) a *scheduled* run executes as.
#: Without an active key the scan is disabled (pattern
#: ``QUALITY_AUTO_ASSESS_AGENT_KEY_ID``) — a scheduled run must never be
#: attributed to, or authorized as, an arbitrary human user.
CHANGE_IMPACT_SCHEDULED_AGENT_KEY_ID: str = config(
    "CHANGE_IMPACT_SCHEDULED_AGENT_KEY_ID", default=""
).strip()
#: S7.9 retention/GC. ON by default: without it the run/finding/chain tables
#: grow without bound (spec §5.2). Deletion is guarded — see
#: ``application.change_impact_retention`` for the exact rule (both bounds must
#: allow it, and pinned/decided/gate- or waiver-referenced runs are never
#: touched). ``false`` makes the beat task a no-op.
CHANGE_IMPACT_RETENTION_ENABLED: bool = config(
    "CHANGE_IMPACT_RETENTION_ENABLED", default=True, cast=bool
)
#: Runs kept per change request regardless of age (spec §5.2: 20). ``<= 0``
#: disables the bound; because the TTL bound must hold as well, that deletes
#: nothing.
CHANGE_IMPACT_RETENTION_KEEP_LAST: int = config(
    "CHANGE_IMPACT_RETENTION_KEEP_LAST", default=20, cast=int
)
#: A run must be older than this many days to be deletable once it is beyond
#: ``CHANGE_IMPACT_RETENTION_KEEP_LAST``. ``<= 0`` disables the bound (and thus
#: deletes nothing).
CHANGE_IMPACT_RETENTION_TTL_DAYS: int = config(
    "CHANGE_IMPACT_RETENTION_TTL_DAYS", default=180, cast=int
)
#: Beat cadence of the retention sweep (daily by default); ``<= 0`` creates no
#: beat entry at all.
CHANGE_IMPACT_RETENTION_INTERVAL_MINUTES: int = config(
    "CHANGE_IMPACT_RETENTION_INTERVAL_MINUTES", default=1440, cast=int
)

# D-14 (2026-12-04): retention is operator-configurable and can be switched
# off. ``false`` removes the beat entry entirely; a leftover database-scheduler
# row still runs the task, which re-reads the flag and becomes a no-op.
SUGGESTION_PURGE_ENABLED: bool = config(
    "SUGGESTION_PURGE_ENABLED", default=True, cast=bool
)
#: Cadence of the suggestion expiry sweep; ``<= 0`` also disables it.
SUGGESTION_PURGE_INTERVAL_MINUTES: int = config(
    "SUGGESTION_PURGE_INTERVAL_MINUTES", default=60, cast=int
)

#: Audit archive/purge (DB-04). ``false`` leaves the append-only table alone.
AUDIT_ARCHIVE_ENABLED: bool = config(
    "AUDIT_ARCHIVE_ENABLED", default=True, cast=bool
)
#: Cron-like schedule of the monthly archive: day-of-month, hour, minute.
AUDIT_ARCHIVE_DAY_OF_MONTH: int = config(
    "AUDIT_ARCHIVE_DAY_OF_MONTH", default=1, cast=int
)
AUDIT_ARCHIVE_HOUR: int = config("AUDIT_ARCHIVE_HOUR", default=0, cast=int)
AUDIT_ARCHIVE_MINUTE: int = config(
    "AUDIT_ARCHIVE_MINUTE", default=0, cast=int
)

#: Issue #1578: QUAL-P1 emits at most this many individual findings per audit
#: run, plus one summary finding naming the remainder.
QUAL_P1_MAX_FINDINGS: int = config(
    "QUAL_P1_MAX_FINDINGS", default=50, cast=int
)

# Plan A T-A4-7: the inbound Honcho webhook receiver is unauthenticated by
# design (the HMAC in ``X-Honcho-Signature`` is its credential), so it needs a
# ceiling of its own rather than the shared ``anon`` budget — see
# ``rest_api.throttling.MemoryWebhookRateThrottle`` for the 120/min reasoning.
# Follows the standard ``_throttle_rate`` convention: an EMPTY value disables
# the throttle, which is acceptable here because the HMAC verification (not
# this counter) is the security boundary.
MEMORY_WEBHOOK_RATE: str = _throttle_rate(
    "MEMORY_WEBHOOK_RATE", prod="120/min", non_prod="20000/min"
)
# Spec 2026-11-28 §5.2 / plan S7.8: budget of the manual change-impact analysis
# trigger (``POST /change-requests/{id}/analyze-impact/`` and
# ``change_request.analyze_impact``). One run walks the workspace graph and may
# spend the tenant's LLM budget, so the budget is **per workspace over the
# window in this rate string** — shipped as a day, which is the "Tagescap je
# Workspace" of §5.2. Consumed by
# ``admin_ops.rate_limits.consume_change_impact_analyze_budget`` for both
# transports; a forced run additionally has its own 1/CR/hour limit (a code
# constant, not tunable). Like ``QUALITY_ASSESS_RATE``: an empty value means the
# default, never unlimited.
CHANGE_IMPACT_ANALYZE_RATE: str = config(
    "CHANGE_IMPACT_ANALYZE_RATE", default="200/day"
).strip()
# ---------------------------------------------------------------------------
# Django admin brute-force lockout (issue #1135)
#
# The REST /auth/login/ endpoint has cache-based failure throttles (above), but
# /admin/login/ shared none of them and accepted unlimited password guesses.
# #1135 records the binding decision to close this with a small CUSTOM DB-backed
# lockout (no django-axes), keyed on (client IP, username-digest), evaluated in
# auth_tenancy.admin_lockout and surfaced by auth_tenancy.admin_login.
#
# Defaults: lock after 5 failed attempts within a 15-minute window, for a
# 15-minute cool-down. The whole feature can be switched off with
# ADMIN_LOGIN_LOCKOUT_ENABLED. All four values are environment-overridable via
# decouple (same convention as the throttle block above).
# ---------------------------------------------------------------------------
ADMIN_LOGIN_LOCKOUT_ENABLED: bool = config(
    "ADMIN_LOGIN_LOCKOUT_ENABLED", default=True, cast=bool
)
ADMIN_LOGIN_LOCKOUT_THRESHOLD: int = config(
    "ADMIN_LOGIN_LOCKOUT_THRESHOLD", default=5, cast=int
)
ADMIN_LOGIN_LOCKOUT_WINDOW_SECONDS: int = config(
    "ADMIN_LOGIN_LOCKOUT_WINDOW_SECONDS", default=900, cast=int
)
ADMIN_LOGIN_LOCKOUT_DURATION_SECONDS: int = config(
    "ADMIN_LOGIN_LOCKOUT_DURATION_SECONDS", default=900, cast=int
)

# ---------------------------------------------------------------------------
# TOTP second factor for staff accounts (#1308, Plan E / WP E3.2)
#
# The second factor itself lives in ``auth_tenancy/services/mfa.py``; these are
# its policy knobs. Everything is environment-overridable (same decouple
# convention as the lockout block above) because the enforcement level in
# particular is a per-deployment rollout decision, not a code decision.
#
# ``MFA_STAFF_ENFORCEMENT`` is the rollout dial and deliberately has three
# values rather than a boolean:
#   ``off``      — feature disabled; ``mfa_required()`` always answers False.
#   ``optional`` — users who enrolled get challenged, everyone else unaffected
#                  (the default: no deployment is locked out by upgrading).
#   ``required`` — staff/superuser accounts must present a second factor. This
#                  is a deliberate cutover (WP E3.9), not a default, because it
#                  locks out every staff account that has not enrolled.
# ---------------------------------------------------------------------------
MFA_STAFF_ENFORCEMENT: str = config(
    "MFA_STAFF_ENFORCEMENT", default="optional"
).strip().lower()
MFA_ENFORCEMENT_MODES: tuple[str, ...] = ("off", "optional", "required")
if MFA_STAFF_ENFORCEMENT not in MFA_ENFORCEMENT_MODES:
    raise ImproperlyConfigured(
        f"MFA_STAFF_ENFORCEMENT must be one of {MFA_ENFORCEMENT_MODES}, got "
        f"{MFA_STAFF_ENFORCEMENT!r}."
    )

#: Issuer label rendered into the ``otpauth://`` provisioning URI and shown by
#: the authenticator app. Deployment-specific so several installations are
#: distinguishable in one user's app.
MFA_TOTP_ISSUER: str = config("MFA_TOTP_ISSUER", default="ReqogniLoom").strip()

#: Consecutive failed second-factor attempts (TOTP or recovery code) before the
#: device is locked for ``MFA_LOCKOUT_SECONDS``.
MFA_MAX_FAILED_ATTEMPTS: int = config("MFA_MAX_FAILED_ATTEMPTS", default=5, cast=int)
#: Lock duration after ``MFA_MAX_FAILED_ATTEMPTS`` failures.
MFA_LOCKOUT_SECONDS: int = config("MFA_LOCKOUT_SECONDS", default=900, cast=int)
#: Lifetime of a signed login challenge between password step and second step.
MFA_CHALLENGE_TTL_SECONDS: int = config(
    "MFA_CHALLENGE_TTL_SECONDS", default=300, cast=int
)
#: Hard cap on the challenge lifetime (security review F6). A challenge is a
#: proof that the password step already succeeded, so a long-lived one is a
#: long-lived credential; 900 s matches ``MFA_LOCKOUT_SECONDS`` and is far above
#: any human two-step login. Refused at startup rather than clamped, so a
#: misconfiguration is visible instead of silently reinterpreted. Re-checked in
#: ``auth_tenancy.services.mfa.challenge_ttl_seconds`` so an override cannot
#: widen it.
MFA_CHALLENGE_TTL_MAX_SECONDS: int = 900
if not 0 < MFA_CHALLENGE_TTL_SECONDS <= MFA_CHALLENGE_TTL_MAX_SECONDS:
    raise ImproperlyConfigured(
        "MFA_CHALLENGE_TTL_SECONDS must be between 1 and "
        f"{MFA_CHALLENGE_TTL_MAX_SECONDS}, got {MFA_CHALLENGE_TTL_SECONDS}."
    )
#: Clock-drift tolerance in TOTP time steps. 1 = accept the previous, current
#: and next 30-second step (3 valid codes out of 1e6) — the plan's binding
#: brute-force budget, so raising this widens the guessable space linearly.
MFA_TOTP_VALID_WINDOW: int = config("MFA_TOTP_VALID_WINDOW", default=1, cast=int)
#: Hard cap on the clock-drift window. At window=2 five codes out of 1e6 are
#: accepted per attempt, which is the point where the brute-force budget stops
#: being defensible; beyond that a "fix" for bad server clocks would quietly
#: become a security regression. Refused at startup rather than clamped, so a
#: misconfiguration is visible instead of silently reinterpreted (same reasoning
#: as MFA_ENROLL_GRANT_TTL_SECONDS below). Re-checked in
#: ``auth_tenancy.services.mfa.totp_valid_window`` so an override cannot widen it.
MFA_TOTP_VALID_WINDOW_MAX: int = 2
if not 0 <= MFA_TOTP_VALID_WINDOW <= MFA_TOTP_VALID_WINDOW_MAX:
    raise ImproperlyConfigured(
        "MFA_TOTP_VALID_WINDOW must be between 0 and "
        f"{MFA_TOTP_VALID_WINDOW_MAX}, got {MFA_TOTP_VALID_WINDOW}."
    )
#: Lifetime of an administrator-issued enrollment grant (ENT-E7 = A). Hard-capped
#: at 24 h: a longer-lived grant is a standing enrollment permission, which is
#: exactly the "anyone with the password can enroll their own device" hole the
#: grant exists to close (QR-S01). Refused at startup rather than clamped, so a
#: misconfiguration is visible instead of silently reinterpreted.
MFA_ENROLL_GRANT_TTL_SECONDS: int = config(
    "MFA_ENROLL_GRANT_TTL_SECONDS", default=86400, cast=int
)
MFA_ENROLL_GRANT_MAX_TTL_SECONDS: int = 86400
if MFA_ENROLL_GRANT_TTL_SECONDS > MFA_ENROLL_GRANT_MAX_TTL_SECONDS:
    raise ImproperlyConfigured(
        "MFA_ENROLL_GRANT_TTL_SECONDS must not exceed "
        f"{MFA_ENROLL_GRANT_MAX_TTL_SECONDS} (24 h), got "
        f"{MFA_ENROLL_GRANT_TTL_SECONDS}."
    )

# ---------------------------------------------------------------------------
# Default trace-link types for a new workspace (issue #989).
#
# A workspace carries its own "standard link type" (pre-selected when creating
# a trace link) and "decomposition link type". Both stay per-workspace
# overridable in Settings -> Traceability; these environment-level defaults only
# decide what a NEW workspace starts with (and the fallback for a workspace
# whose column is empty), so a deployment is reproducible instead of depending
# on whatever the seed produced.
#
# Both values must be keys of link_types.builtin.BUILTIN_LINK_TYPES; an unknown
# value is ignored at read time (see link_types.defaults) rather than breaking
# workspace creation.
# ---------------------------------------------------------------------------
DEFAULT_TRACE_LINK_TYPE: str = config(
    "DEFAULT_TRACE_LINK_TYPE", default="references"
).strip()
DEFAULT_DECOMPOSITION_LINK_TYPE: str = config(
    "DEFAULT_DECOMPOSITION_LINK_TYPE", default="decomposes"
).strip()

# ---------------------------------------------------------------------------
# Django REST Framework — ARCH-L1-002 RestApiAdapter
# COMP-RA-003 AuthEnforcer: AuthTenancyAuthentication provides Bearer+API-Key auth.
# COMP-RA-003 RbacPermission: enforces RBAC matrix (REQ-L2-RA-005, REQ-L2-RA-006).
# COMP-RA-002 StandardPagination: offset-based, default 25, max 100 (REQ-L2-RA-010).
# ---------------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        # COMP-RA-003: Delegates token validation to auth_tenancy (IF-RA-EXT-OUT-004)
        "rest_api.auth_enforcer.BearerTokenAuthentication",
        # Fallback for admin UI and browsable API
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        # COMP-RA-003: RBAC enforcement before ApplicationService delegation
        "rest_api.auth_enforcer.RbacPermission",
    ],
    # #1388: a view without a serializer must still publish a real operation.
    # The base AutoSchema answers ``None`` (→ "No response body" + the
    # "unable to guess serializer" error); ReqLoAutoSchema publishes a marked
    # permissive fallback instead. This is DRF's setting, which is what
    # drf-spectacular 0.30 (and ``@extend_schema``) actually read.
    "DEFAULT_SCHEMA_CLASS": "rest_api.schema.ReqLoAutoSchema",
    # REQ-071: unify all DRF errors into {"error": {"code", "message", "details"}}
    "EXCEPTION_HANDLER": "rest_api.error_envelope.reqogniloom_exception_handler",
    # COMP-RA-002: Pagination — default 25, max 100 (REQ-L3-RA002-003).
    # Individual views may raise their own ceiling (see
    # rest_api.serializers.TraceLinkPagination, #571); the applied page size
    # and that ceiling are echoed in every paginated response.
    "DEFAULT_PAGINATION_CLASS": "rest_api.serializers.StandardPagination",
    "PAGE_SIZE": 25,
    # Filter/ordering backends (REQ-L2-RA-010)
    "DEFAULT_FILTER_BACKENDS": [
        "rest_framework.filters.OrderingFilter",
        "rest_framework.filters.SearchFilter",
    ],
    # #269 finding 1: a generic cap applies to EVERY endpoint, not just the two
    # auth endpoints that used to opt in. The two classes are mutually
    # exclusive per request (one keys on the auth context, the other on the IP
    # of a request that has none).
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_api.throttling.AuthContextUserRateThrottle",
        "rest_api.throttling.AuthContextAnonRateThrottle",
    ],
    # Rates come from the env-configurable settings above. ``None`` (from an
    # empty env value) makes DRF treat the scope as unlimited.
    "DEFAULT_THROTTLE_RATES": {
        "user": API_RATE_LIMIT_USER or None,
        "anon": API_RATE_LIMIT_ANON or None,
        # #72/#269: brute-force cap on the public login endpoint. Counts only
        # failed attempts, keyed per (IP, username) — see rest_api.throttling.
        "login": LOGIN_THROTTLE_RATE or None,
        "login_ip": LOGIN_IP_THROTTLE_RATE or None,
        # #135: throttle the refresh endpoint like login — it is unauthenticated
        # (validated only via the refresh cookie) and public.
        "refresh": REFRESH_THROTTLE_RATE or None,
        # SYSTEMAUDIT-2026-08-27 finding A. The scopes live here (rather than in
        # a separate MCP-only dict) so mcp_server.throttling resolves its rates
        # through the very same DynamicRateThrottle/api_settings path as the
        # REST throttles — one mechanism, one place to reconfigure, and
        # override_settings works identically in both test suites.
        "mcp_key": MCP_RATE_LIMIT_KEY or None,
        "mcp_ip": MCP_RATE_LIMIT_IP or None,
        # Plan B B5-T3 (#378): LLM spend guard for POST .../quality/assess/.
        # ``or "60/hour"`` (not ``or None``) — see QUALITY_ASSESS_RATE above.
        "quality_assess": QUALITY_ASSESS_RATE or "60/hour",
        # Issue #1792: LLM spend guard for the on-demand artifact summary.
        # Same "never unlimited" rule as quality_assess — see
        # ARTIFACT_SUMMARY_RATE above.
        "artifact_summary": ARTIFACT_SUMMARY_RATE or "60/hour",
        # Plan A T-A4-7: inbound Honcho webhook receiver (HMAC-authenticated,
        # unauthenticated by JWT). See rest_api.throttling.
        "memory_webhook": MEMORY_WEBHOOK_RATE or None,
        # Spec 2026-11-28 §5.2 / plan S7.8: the manual change-impact analysis
        # trigger. ``or "200/day"`` (not ``or None``) — an unthrottled graph
        # walk is a cost incident, not a load-test switch. Consumed with a
        # WORKSPACE dimension by
        # ``admin_ops.rate_limits.consume_change_impact_analyze_budget``.
        "change_impact_analyze": CHANGE_IMPACT_ANALYZE_RATE or "200/day",
    },
}

# SEC-02: outbound webhook targets are SSRF-checked by llm_adapter.url_guard.
# The lists are empty by default (public HTTP(S) only). Operators that must
# deliver to an internal receiver opt in per host or globally.
WEBHOOK_ALLOWED_HOSTS: str = config(
    "WEBHOOK_ALLOWED_HOSTS", default="", cast=str
)
WEBHOOK_ALLOW_PRIVATE_URL: bool = config(
    "WEBHOOK_ALLOW_PRIVATE_URL", default=False, cast=bool
)

# ---------------------------------------------------------------------------
# ADR-011 — two-level authorization axis (SEC-02 / SEC-03)
# ---------------------------------------------------------------------------
# The central resource-scope classifier (auth_tenancy.resource_scope) derives
# the workspace fence from the target object. ADR-013 (amending ADR-011) fixes
# the collection-route rule and flips this default ON: the coverage gate
# (rest_api/tests/test_resource_scope_coverage.py) is green and the seam now
# distinguishes object routes (fail-closed) from list/create collections without
# turning every flat request into a 403. Set the env var to "false" for a
# rollback window; the repository default enforces DEFAULT-DENY (ADR-011).
AUTHZ_WORKSPACE_SCOPE_ENFORCED: bool = config(
    "AUTHZ_WORKSPACE_SCOPE_ENFORCED", default=True, cast=bool
)
# The API-key workspace_ids fence (SEC-03) is narrower — it only affects keys
# carrying a non-empty fence — and mirrors the MCP dispatcher, so it is on by
# default. Set to False to fall back to the pre-ADR behaviour for a rollout
# window (Policy-Migrationsfenster, SECTRACK-01).
AUTHZ_API_KEY_WORKSPACE_FENCE_ENFORCED: bool = config(
    "AUTHZ_API_KEY_WORKSPACE_FENCE_ENFORCED", default=True, cast=bool
)
# SEC-03: bound request bodies. File uploads are additionally capped per view
# (CSV/ReqIF: 25 MiB) because Django's FILE_UPLOAD_MAX_MEMORY_SIZE only decides
# where an upload is buffered, not whether it is accepted.
DATA_UPLOAD_MAX_MEMORY_SIZE = config(
    "DATA_UPLOAD_MAX_MEMORY_SIZE", default=25 * 1024 * 1024, cast=int
)
FILE_UPLOAD_MAX_MEMORY_SIZE = config(
    "FILE_UPLOAD_MAX_MEMORY_SIZE", default=25 * 1024 * 1024, cast=int
)

# ---------------------------------------------------------------------------
# drf-spectacular — OpenAPI auto-generation (COMP-RA-005)
# REQ-L3-RA005-001: securitySchemes defines Bearer token authentication.
# REQ-L3-RA005-001: Schema endpoint served without auth (SERVE_INCLUDE_SCHEMA=False
#   means drf-spectacular does not include the schema URL in its own output;
#   the schema URL is accessible publicly via the URL conf).
# ---------------------------------------------------------------------------
SPECTACULAR_SETTINGS = {
    "TITLE": "ReqogniLoom API",
    "DESCRIPTION": (
        "AI-native Requirements Management Tool. "
        "Dual-interface: REST API + MCP Server (ADR-01). "
        "All endpoints require authentication (REQ-L2-RA-005): an X-API-Key "
        "header, a Bearer token, or the session cookie — see the BearerAuth "
        "security scheme for the precedence and the fail-closed rule. "
        "Schema endpoints (/api/v1/schema/, /api/v1/schema/swagger-ui/) are public."
        # #1397: which resources support conditional requests (and which do not).
        "\n\n" + CONDITIONAL_REQUESTS_DESCRIPTION
    ),
    # AUD-031: only a fallback. The API major version matches the /api/v1/
    # routing; the live product version is injected as info.version by
    # rest_api.openapi.enforce_common_error_responses on every generated
    # document, so no literal product version is hard-coded here.
    "VERSION": "v1",
    "SERVE_INCLUDE_SCHEMA": False,
    # #1388: clear the per-build record of views that used the fallback before
    # the endpoints are inspected, so the completeness gate observes exactly
    # this document's fallbacks (not a previous test's).
    #
    # NOTE: the schema class itself is NOT configured here. drf-spectacular
    # 0.30 reads ``api_settings.DEFAULT_SCHEMA_CLASS`` (DRF's own setting), not
    # a ``SPECTACULAR_SETTINGS`` key — see the REST_FRAMEWORK block below.
    "PREPROCESSING_HOOKS": [
        "rest_api.schema.reset_untyped_view_usage",
    ],
    # REQ-L3-RA005-001: Bearer token security scheme
    "SECURITY": [{"BearerAuth": []}],
    "COMPONENT_SPLIT_REQUEST": True,
    "SCHEMA_PATH_PREFIX": "/api/v1/",
    # INT-06 (findings 075/090): the schema must declare the common 4xx/5xx
    # error responses on the operations (``COMMON_ERROR_RESPONSES`` was a dead
    # declaration) and must not advertise a ``cookieAuth`` scheme that no
    # operation references. The hook is additive: an operation that already
    # declares a status keeps its own response.
    "POSTPROCESSING_HOOKS": [
        "rest_api.openapi.enforce_common_error_responses",
        # #2078/#2089: the generic transitions action serves GET and POST from
        # one method, so spectacular inferred the entity request there.
        "rest_api.schema_postprocess.patch_workflow_transition_request_bodies",
    ],
    # Security schemes for OpenAPI spec
    "APPEND_COMPONENTS": {
        "securitySchemes": {
            "BearerAuth": {
                "type": "http",
                "scheme": "bearer",
                "bearerFormat": "JWT",
                "description": (
                    "Bearer token authentication. "
                    "Use 'Authorization: Bearer <token>' header. "
                    "Two credentials are accepted, and the header order is the "
                    "resolution order: 'X-API-Key: reqlo_…' takes precedence "
                    "over 'Authorization: Bearer', which in turn takes "
                    "precedence over the httpOnly reqogniloom_access cookie. "
                    "A credential that is present but INVALID is rejected "
                    "(401, code 'invalid_api_key') rather than skipped in favour "
                    "of the next one — a present-but-wrong X-API-Key is not "
                    "ignored, and the Bearer credential is then never "
                    "evaluated. An EMPTY X-API-Key header counts as absent. "
                    "A reqlo_-prefixed key sent as "
                    "'Authorization: Bearer <key>' is a separate transport and "
                    "keeps the generic catalogue text."
                ),
            }
        }
    },
}

# ---------------------------------------------------------------------------
# AuthAndTenancy JWT — ARCH-L1-011 (REQ-L1-010, COMP-AT-001)
# Shared HS256 secret + issuer/audience used by BOTH the issuer
# (AuthenticationService.issue_token, password login) and the validator
# (AuthenticationService.validate_bearer_token). Both ends MUST read these same
# values so issued tokens round-trip through BearerTokenAuthentication.
# No secret is hard-coded in code; this MUST be set via the AUTH_JWT_SECRET env var
# in all environments (both test and production).
# ---------------------------------------------------------------------------
AUTH_JWT_SECRET: str = _get_required_secret("AUTH_JWT_SECRET")
# Same weak-secret gate as SECRET_KEY (audit finding #2): a known HS256 secret
# makes every access token forgeable, including its tenant_id/user_id claims.
_validate_secret_strength(
    "AUTH_JWT_SECRET", AUTH_JWT_SECRET, enforce=_SECRET_STRENGTH_ENFORCED
)

# SA-34 (SYSTEMAUDIT-2026-08-27 §4.6 F11) — server-side pepper for API-key
# hashes. Stored ONLY here / in the environment, never in a database column:
# the whole point is that a stolen database dump is not sufficient to test
# candidate keys offline. Keys are 40 random characters, so the bare SHA-256 was
# never brute-forceable; the pepper is defence in depth.
#
# OPTIONAL AT THIS LAYER, ENFORCED IN PRODUCTION. The setting itself keeps
# default="" so development and tests can run without one, but a production
# context is fail-closed: reqogniloom.E001 (missing/empty) and reqogniloom.E002
# (weak value) are Error-level Django system checks, so every process that runs
# the checks refuses to start — `manage.py check`, `runserver`, and the compose
# stack's one-shot `migrate` container. The residual gap (a bare
# `gunicorn reqogniloom.asgi:application` start that runs no check step) is a
# documented risk, not a guarantee: see `docs/runbooks/secret-rotation.md` §2.
#
# ROLLOUT — NOT retroactive. Setting this peppers *new* keys (stored with a
# "sha256p1:" prefix). Keys already in the database stay unpeppered ("sha256:")
# and keep working, because the plaintext needed to re-hash them is by design
# not recoverable. The fleet is mixed until every key has been rotated; until
# then the old rows carry exactly the pre-fix risk.
#
# CHANGING or UNSETTING the value invalidates every peppered key — rotating the
# pepper is a forced key-rotation event for all clients, so treat it like
# rotating FIELD_ENCRYPTION_KEY, not like a config tweak.
API_KEY_PEPPER: str = config("API_KEY_PEPPER", default="")

AUTH_JWT_ISSUER: str = config("AUTH_JWT_ISSUER", default="reqogniloom")
AUTH_JWT_AUDIENCE: str = config("AUTH_JWT_AUDIENCE", default="reqogniloom-api")
# Access-token lifetime in seconds (#77: reduced from 12h to 60min — a stolen/
# leaked access token now only has a 1h window instead of 12h. Safe to ship
# because PR #247 (silent JWT refresh via POST /api/v1/auth/refresh/, retried
# transparently by the SPA on a 401) is merged — users are not force-logged-out
# hourly.
AUTH_JWT_TTL_SECONDS: int = config("AUTH_JWT_TTL_SECONDS", default=3600, cast=int)
# Refresh-token lifetime in seconds (default 30d, GitHub #135). The refresh
# token lets the SPA silently mint a new access token when the short-lived
# access cookie expires mid-session, instead of hard-logging the user out.
AUTH_JWT_REFRESH_TTL_SECONDS: int = config(
    "AUTH_JWT_REFRESH_TTL_SECONDS", default=2592000, cast=int
)

# #696 (review finding C-3) — DEPRECATION flag for the login response body token.
#
# The login response used to be the only way to obtain a credential, so it still
# returns `token` for the E2E login helper and API/CI tooling. The browser SPA
# never reads it: it authenticates via the httpOnly access cookie (REQ-052).
# Any *new* JS caller that persists the body token would re-open exactly the
# XSS token-theft vector REQ-052 closed, so the field is deprecated.
#
# Default True = today's behaviour (no breaking change for existing tooling).
# Set AUTH_LOGIN_INCLUDE_BODY_TOKEN=False to omit the field; cookie auth and
# every other client are unaffected. Recommended follow-up: flip this default
# once the known in-repo consumers (e2e/helpers/auth.ts,
# e2e/helpers/preconditions.ts) and external API clients have migrated, i.e.
# after a deprecation window.
AUTH_LOGIN_INCLUDE_BODY_TOKEN: bool = config(
    "AUTH_LOGIN_INCLUDE_BODY_TOKEN", default=True, cast=bool
)

# SA-32 (SYSTEMAUDIT-2026-08-27 §4.6 F7) — refresh-token rotation now detects
# reuse: presenting an already-exchanged token revokes the whole session family.
#
# 0 = strict (default). Raise it only if the multi-tab false positive shows up
# in practice: browser cookies are shared across tabs but the SPA's single-flight
# refresh guard is per JS context, so two tabs can legitimately submit the same
# refresh token at once, and strict detection logs both out. A non-zero window
# tolerates a replay that arrives within N seconds of the real rotation — which
# also means a thief replaying inside that window is not detected.
# See AuthenticationService.rotate_refresh_token.
AUTH_REFRESH_REUSE_GRACE_SECONDS: float = config(
    "AUTH_REFRESH_REUSE_GRACE_SECONDS", default=0, cast=float
)

# ---------------------------------------------------------------------------
# LLM Provider — ARCH-L1-009 LlmAdapter (ADR-02 Provider Abstraction)
# Supported: mock | anthropic | openai | ollama | azure
# ---------------------------------------------------------------------------
LLM_PROVIDER: str = config("LLM_PROVIDER", default="mock")
LLM_API_KEY: str = config("LLM_API_KEY", default="")
LLM_BASE_URL: str = config("LLM_BASE_URL", default="")
LLM_MODEL: str = config("LLM_MODEL", default="")

# SA-33 (SYSTEMAUDIT-2026-08-27 §4.6 F9) / AI-003 — SSRF guard on every LLM
# base_url. The validator is invoked centrally for ALL config sources (env
# ``LLM_BASE_URL`` / ``LLM_API_BASE_URL``, persisted ``LlmSettings.base_url``,
# and explicit provider configs), before any server-side request is issued. An
# internal address turns the LLM adapter into a proxy into the private network
# (cloud metadata at 169.254.169.254, the DB/Redis containers…).
#
# The default is environment-dependent on purpose. A self-hosted Ollama at
# ``http://ollama:11434`` is a supported, documented configuration and lives on
# a private address by definition, so denying private targets in development
# would break the local setup for no security gain (the private network there is
# the developer's own machine). In production the flag is off and an operator
# who genuinely runs an internal model endpoint must opt in explicitly — ideally
# via the narrower LLM_BASE_URL_ALLOWED_HOSTS rather than the blanket flag.
#
# Residual risk: DNS rebinding is NOT covered — see llm_adapter/url_guard.py.
LLM_ALLOW_PRIVATE_BASE_URL: bool = config(
    "LLM_ALLOW_PRIVATE_BASE_URL", default=_IS_NON_PROD, cast=bool
)
# Comma-separated hosts that may resolve to a private address regardless of the
# flag above, e.g. "ollama,llm.internal".
LLM_BASE_URL_ALLOWED_HOSTS: str = config("LLM_BASE_URL_ALLOWED_HOSTS", default="")

# ---------------------------------------------------------------------------
# Prompt template source (issue #2265) — where prompt slot bodies come from
#
# One replaceable layer, three operating modes (documented in
# application/prompt_source.py and .env.example):
#   builtin     factory text in code (default, historical behaviour)
#   git-pinned  read-only templates from a git ref; the ref MUST be a tag or a
#               commit SHA. A branch name (main/master/...) is a moving
#               pointer and is refused as a configuration error at startup.
#   local       a directory of <slot>.md operator overrides
#
# Resolution order: workspace PromptTemplate row -> tenant-global row ->
# configured source -> factory default. Provenance is reported for every
# resolved slot (git ref + resolved SHA, local path, row version, "factory").
#
# Validation runs here, at settings import, so a bad pin fails the process
# start instead of silently serving factory prompts later.
# ---------------------------------------------------------------------------
PROMPT_SOURCE_MODE: str = config("PROMPT_SOURCE_MODE", default="builtin")
PROMPT_SOURCE_REPO: str = config("PROMPT_SOURCE_REPO", default="")
PROMPT_SOURCE_REF: str = config("PROMPT_SOURCE_REF", default="")
PROMPT_SOURCE_PATH: str = config("PROMPT_SOURCE_PATH", default="slots/")
PROMPT_SOURCE_LOCAL_DIR: str = config("PROMPT_SOURCE_LOCAL_DIR", default="")
PROMPT_SOURCE_CACHE_DIR: str = config("PROMPT_SOURCE_CACHE_DIR", default="")
PROMPT_SOURCE_TIMEOUT_SECONDS: float = config(
    "PROMPT_SOURCE_TIMEOUT", default=30, cast=float
)
PROMPT_SOURCE_AUTH_TOKEN: str = config("PROMPT_SOURCE_AUTH_TOKEN", default="")

# Admin-configured prompt libraries (database rows, /api/v1/system/prompt-sources/)
# are fetched server-side from a URL an admin typed, so they are an SSRF surface
# exactly like LLM_BASE_URL. Same policy, same escape hatches, separate switches
# — enabling a self-hosted Ollama must not also open the prompt-library fetcher.
# Default mirrors LLM_ALLOW_PRIVATE_BASE_URL: permissive outside production
# (a GitLab on the dev machine's private network is the normal case there),
# deny in production, where an operator opts in deliberately — preferably via
# the narrower host list below. The admin-configured URL is https-only and may
# carry no credentials (application/prompt_source.validate_remote_repo_url);
# the env-driven PROMPT_SOURCE_REPO above is NOT affected by either switch,
# because configuring it already requires deployment access.
PROMPT_SOURCE_ALLOW_PRIVATE_REPO: bool = config(
    "PROMPT_SOURCE_ALLOW_PRIVATE_REPO", default=_IS_NON_PROD, cast=bool
)
# Comma-separated hosts that may resolve to a private address regardless of the
# flag above, e.g. "gitlab.internal".
PROMPT_SOURCE_ALLOWED_HOSTS: str = config("PROMPT_SOURCE_ALLOWED_HOSTS", default="")
# Escape hatch for the test suite and local experiments: allows an
# admin-configured (database) prompt source to point at a local repository path
# instead of an https URL. Default False in EVERY environment — the strict
# policy is what keeps an admin-editable field from reading the container's
# filesystem. Not to be enabled in a deployment.
PROMPT_SOURCE_ALLOW_LOCAL_DB_REPO: bool = config(
    "PROMPT_SOURCE_ALLOW_LOCAL_DB_REPO", default=False, cast=bool
)

try:
    _validate_prompt_source_config(
        _PromptSourceConfig(
            mode=PROMPT_SOURCE_MODE,
            repo=PROMPT_SOURCE_REPO,
            ref=PROMPT_SOURCE_REF,
            path=PROMPT_SOURCE_PATH,
            local_dir=PROMPT_SOURCE_LOCAL_DIR,
            cache_dir=PROMPT_SOURCE_CACHE_DIR,
            timeout_seconds=PROMPT_SOURCE_TIMEOUT_SECONDS,
            auth_token=PROMPT_SOURCE_AUTH_TOKEN,
        )
    )
except _PromptSourceConfigError as _prompt_source_exc:
    raise ImproperlyConfigured(
        f"Invalid prompt source configuration: {_prompt_source_exc}"
    ) from _prompt_source_exc

# REQ-084 / issue #2333: per-request budget (seconds) for a synchronous LLM
# call on the request thread. This is the *request* cap of the timeout budget
# (docs/AI-TIMEOUT-BUDGET.md, T2) -- Gunicorn's ``--timeout`` (T5) is NOT one:
# it is the worker heartbeat, which a long-running request defeats as long as
# the event loop keeps ticking. 60 s gives a single-artifact prompt ~2.4x the
# headroom of the old 25 s while staying a third of the workspace-wide cap
# below, so a hung call is still cut off long before it can pin a worker.
# Enforced centrally in the CapabilityRouter sync path AND by every free-form
# service ``_complete`` that resolves its timeout via llm_adapter.timeouts;
# async Celery calls are bounded separately (CELERY_TASK_*_TIME_LIMIT).
LLM_SYNC_TIMEOUT_SECONDS: int = config("LLM_SYNC_TIMEOUT", default=60, cast=int)

# Issue #342: workspace-wide prompts (glossary derivation from a whole
# workspace, traceability.suggest_links, audit.ai_review, architecture
# decomposition, bundle compression) legitimately need far more than the
# per-artifact cap above and always ran into it, surfacing as an
# INTERNAL_ERROR / HTTP 500. They run under this longer, separate cap
# instead; the default stays authoritative for every other call so a
# genuinely hung single-artifact request is still cut off quickly. The set of
# purposes this applies to lives in ``llm_adapter.timeouts``.
# NOTE: an outer HTTP proxy timeout applies on top -- nginx is configured with
# ``proxy_read_timeout 300s`` (frontend/nginx.conf, T7), which must stay above
# this value; the browser's AI budget is 290 s (frontend/src/api/client.ts, T9).
LLM_LONG_RUNNING_TIMEOUT_SECONDS: int = config(
    "LLM_LONG_RUNNING_TIMEOUT", default=180, cast=int
)

# Issue #990: timeout for the admin system-health probes that make a *real*
# external round-trip (memory/embedding backend). The old hard 1.0s socket
# timeout was below any realistic embedding latency, so a perfectly healthy
# Ollama/Honcho answered too late and the dialog reported the backend as
# "AUSGEFALLEN" while `GET /health/` said `ok`. Local Redis/Celery probes keep
# their own short 1s budget (they are in-cluster and must stay snappy).
HEALTH_PROBE_TIMEOUT_SECONDS: float = config(
    "HEALTH_PROBE_TIMEOUT", default=10.0, cast=float
)


def _health_strict_readiness(value: str) -> bool:
    """ADR-010 §6: strict (fail-closed) unless the value is exactly ``false``.

    An unset or empty value is strict; fail-closed is default-by-omission.
    """
    return str(value).strip().lower() != "false"


# ADR-010 §6/§4: readiness strictness. Default ``true`` (fail-closed): an
# unhealthy mandatory dependency yields HTTP 503. Only an explicit ``false``
# switches ``/health/ready`` to the "degraded-200" fallback mode. This is
# deployment/operator configuration, never a runtime user switch, and is not
# exposed through the app UI.
HEALTH_STRICT_READINESS: bool = config(
    "HEALTH_STRICT_READINESS", default=True, cast=_health_strict_readiness
)

# Issue #1959: opt into the corpus-wide embedding-model drift counts published
# by the read-only ``SECURITY DEFINER`` function created in
# ``persistence/0156_embedding_drift_definer_function``. Default OFF keeps the
# historical graceful-degradation behaviour byte for byte: an unauthenticated
# /health request sets no tenant, the embedding tables are FORCE ROW LEVEL
# SECURITY, and the app role cannot bypass it, so the aggregate is RLS-shadowed
# and reported as ``unknown`` (with one warning pointing at the authoritative
# management command). Turn this on once the function + grant are deployed: the
# advisory then carries numeric, corpus-wide counts without the "unknown"
# warning. No acknowledge/silence switch exists on purpose — real drift must
# still raise the same warning as today.
HEALTH_EMBEDDING_DRIFT_AUTHORITATIVE: bool = config(
    "HEALTH_EMBEDDING_DRIFT_AUTHORITATIVE", default=False, cast=bool
)

# ADR-010 §3: the HTTP ``Sunset`` date advertised by the deprecated ``/health/``
# alias. ISO-8601 here; the view formats it as an IMF-fixdate at response time.
HEALTH_ALIAS_SUNSET: str = config("HEALTH_ALIAS_SUNSET", default="2027-04-01")

# REQ-106: per-tenant daily token budget. When set (a positive integer), the
# CapabilityRouter rejects further LLM calls for a tenant that has already
# consumed this many tokens in the last 24 hours, returning a structured
# LLM_TOKEN_LIMIT_EXCEEDED error (http_status 429). Default None = unlimited.
TENANT_TOKEN_LIMIT_PER_DAY: int | None = config(
    "TENANT_TOKEN_LIMIT_PER_DAY", default=None, cast=lambda v: int(v) if v else None
)

# #606: hard cap on a user's ACTIVE (non-revoked) API keys — was a fixed
# constant (10), too low for CI/CD environments where multiple agents/QA
# runs each create their own key for isolation. Configurable per-deployment
# instead of requiring a code change; default unchanged (10).
MAX_ACTIVE_API_KEYS_PER_USER: int = config(
    "MAX_ACTIVE_API_KEYS_PER_USER", default=10, cast=int
)

# ---------------------------------------------------------------------------
# Celery — ARCH-L1-016 ResilienceOrchestrator (async task queue)
# REQ-057: Support Redis authentication. If REDIS_PASSWORD is set, both URLs
# will include credentials. The password is optional for local development.
# ---------------------------------------------------------------------------
# REQ-057: Redis authentication support. REDIS_PASSWORD env var is optional;
# if set, the URLs will include :password@ before the host. In development
# (empty password), Redis operates without requirepass. Defined here because
# it is consumed by both the Celery URLs below and the cache REDIS_URL.
_REDIS_PASSWORD: str = config("REDIS_PASSWORD", default="")
_CELERY_REDIS_PASSWORD_PART = f":{_REDIS_PASSWORD}@" if _REDIS_PASSWORD else ""
# REDIS_HOST/REDIS_PORT default to the docker-compose service name so the
# existing container setup keeps working unchanged; override for CI runners
# and other environments where redis is reachable under a different host.
_REDIS_HOST: str = config("REDIS_HOST", default="redis")
_REDIS_PORT: str = config("REDIS_PORT", default="6379")
CELERY_BROKER_URL: str = f"redis://{_CELERY_REDIS_PASSWORD_PART}{_REDIS_HOST}:{_REDIS_PORT}/0"
CELERY_RESULT_BACKEND: str = f"redis://{_CELERY_REDIS_PASSWORD_PART}{_REDIS_HOST}:{_REDIS_PORT}/0"

# Beat schedule.
#
# 1. Periodic outbox consumer (REQ-032, DEEP_SYSTEM_ANALYSIS.md BE-1).
#    Drains the domain-event outbox every 5 seconds. poll_and_dispatch claims
#    each row with SELECT FOR UPDATE (skip_locked), so overlapping runs stay
#    idempotent.
# 2. Monthly audit archiving (REQ-L3-AL003-001, SA-24 / Systemaudit 2026-08-27
#    §4.1 #9). ``audit.archive_lifecycle_manager`` existed as a registered
#    shared_task and documented its own schedule in its docstring, but was never
#    wired into this dict — so the retention job never ran, no month partition
#    was ever exported to cold storage, and ``audit_entry`` grew without bound.
#    The cadence below is the one the task's own docstring specifies (00:00 on
#    the 1st of each month); it is fail-safe by construction — it exports first
#    and only drops the partition when the export reported success, and it
#    no-ops with a warning when AUDIT_COLD_STORAGE_BACKEND is unconfigured.
# 3. Celery-beat liveness heartbeat (issue #822). The epoch timestamp is *not*
#    written by a scheduled task any more (issue #2295): beat itself writes it
#    on every scheduler tick. The scheduler is
#    ``admin_ops.beat_scheduler.HeartbeatDatabaseScheduler`` (see
#    ``CELERY_BEAT_SCHEDULER`` below), so proving "beat is alive" no longer
#    needs a worker to drain a message from a FIFO queue — the bulk
#    ``application.embed_rows`` backlog on ``default`` used to starve the old
#    ``record-celery-beat-heartbeat`` entry and left readiness at 503 on a
#    healthy stack. The system-health dashboard
#    (backend/admin_ops/health_rest.py) reads the value back and reports the
#    ``celery_beat`` row as ok/down based on its age. The interval is still the
#    single source of truth for the staleness window.
CELERY_BEAT_HEARTBEAT_INTERVAL_SECONDS = 60

# 4. Periodic Honcho dream (Plan A T-A4-2). ``memory.consolidate_all`` asks the
#    memory backend for one consolidation pass per active workspace peer; on
#    ``MEMORY_BACKEND=honcho`` that is the engine's own ``schedule_dream``
#    (T-A4-1 spike) which re-derives the peer representation. Non-Honcho
#    backends report ``unsupported`` and do nothing.
#
#    ``0`` = OFF and is the documented instant switch: with ``0`` no entry is
#    added to the schedule, so beat creates no new ``PeriodicTask`` row. Note
#    that ``CELERY_BEAT_SCHEDULER`` is the DatabaseScheduler — a row synced
#    earlier is not deleted by this change; it keeps firing, and the task then
#    returns ``disabled`` before resolving the backend (so nothing is written).
#    See ``memory/tasks.py::consolidation_interval_minutes`` for the full
#    semantics and the reason the task re-reads the same variable.
#
#    Review F5: the value is parsed by
#    ``memory.consolidation_config.parse_consolidation_interval`` (shared with
#    the task, so the grammar cannot drift) and a typo fails the boot loudly
#    here, at deployment time — unlike the task-time read, which degrades to the
#    default because it must never fail a running worker.
_MEMORY_CONSOLIDATION_INTERVAL_RAW = config(_CONSOLIDATION_INTERVAL_ENV, default="")
try:
    MEMORY_CONSOLIDATION_INTERVAL_MINUTES: int = _parse_consolidation_interval(
        _MEMORY_CONSOLIDATION_INTERVAL_RAW
    )
except ValueError as exc:
    raise ImproperlyConfigured(
        f"{_CONSOLIDATION_INTERVAL_ENV} must be an integer number of minutes "
        f"(0 = off); got {_MEMORY_CONSOLIDATION_INTERVAL_RAW!r}"
    ) from exc

# Issue #2738: scheduled artifact-index completeness reconcile (Qdrant).
# Off by default: deployments opt in after the initial backfill. The task is
# idempotent, lock-protected and bounded per run; it continues a partial gap on
# the next tick. Interval <= 0 removes the beat entry entirely (same "0 = off"
# rule as the other sweeps).
ARTIFACT_INDEX_RECONCILE_ENABLED: bool = config(
    "ARTIFACT_INDEX_RECONCILE_ENABLED", default=False, cast=bool
)
ARTIFACT_INDEX_RECONCILE_INTERVAL_MINUTES: int = config(
    "ARTIFACT_INDEX_RECONCILE_INTERVAL_MINUTES", default=360, cast=int
)
ARTIFACT_INDEX_RECONCILE_BATCH: int = config(
    "ARTIFACT_INDEX_RECONCILE_BATCH", default=500, cast=int
)

CELERY_BEAT_SCHEDULE = {
    # Deliberately no "record-celery-beat-heartbeat" entry (issue #2295): the
    # heartbeat is recorded by the beat scheduler process itself (see
    # CELERY_BEAT_SCHEDULER). Scheduling it through a worker queue made beat
    # liveness depend on queue position, so a bulk embedding backlog kept
    # readiness at 503. The task stays registered as documented legacy
    # (admin_ops/tasks.py) for PeriodicTask rows synced by older deployments.
    "dispatch-outbox-events": {
        "task": "application.dispatch_outbox_events",
        "schedule": timedelta(seconds=5),
    },
    # SPEC-reaction-rules 4.4: picks up queued reaction jobs no on_commit
    # nudge reached (5 s cadence, same pattern as dispatch-outbox-events).
    "sweep-reaction-jobs": {
        "task": "application.sweep_reaction_jobs",
        "schedule": timedelta(seconds=5),
    },
    # ADR-014 §3: delete expired Idempotency-Key records hourly so the replay
    # store stays bounded (TTL × rate).
    "cleanup-import-idempotency": {
        "task": "application.cleanup_import_idempotency_records",
        "schedule": crontab(minute=0),
    },
    # R1/P5 (D14b): bound the EXPORT_DIR disk footprint by purging expired
    # artifact-transfer ZIPs (and their metadata rows) hourly.
    "cleanup-export-snapshots": {
        "task": "application.cleanup_expired_export_snapshots",
        "schedule": crontab(minute=30),
    },
    # S4.8: fail hung ``pending``/``running`` change-impact runs with
    # ``error="timeout"`` so an orphan can never block the gate or the
    # idempotency unique forever (spec §4.2.3, index ``(status, created_at)``).
    "change-impact-watchdog": {
        "task": "application.sweep_change_impact_runs",
        "schedule": timedelta(minutes=CHANGE_IMPACT_WATCHDOG_TICK_MINUTES),
    },
    # S4.12: one tick for every workspace; the per-workspace cadence
    # (``change_impact.schedule_interval_hours``) is evaluated in the task, so a
    # policy change never requires a beat-row resync.
    "change-impact-scheduled-scan": {
        "task": "application.scan_scheduled_change_impact",
        "schedule": timedelta(minutes=CHANGE_IMPACT_SCHEDULE_TICK_MINUTES),
    },
}

# T-A4-2: the dream entry exists only when the cadence is positive. Building the
# key conditionally (instead of always scheduling and no-oping inside the task)
# means ``MEMORY_CONSOLIDATION_INTERVAL_MINUTES=0`` creates no beat entry, so a
# fresh deployment never enqueues ``memory.consolidate_all`` at all. A
# ``PeriodicTask`` row synced while the cadence was positive is owned by the
# database, not by this dict; it keeps firing, which is why the task itself also
# short-circuits on ``<= 0`` (see ``consolidate_all``).
def _memory_consolidation_beat_entry(interval_minutes: int) -> dict | None:
    """Return the beat entry for the periodic dream, or ``None`` when off.

    Single source of the "0 = off" rule at the scheduler level (T-A4-2):
    ``<= 0`` produces no entry, so beat never enqueues ``memory.consolidate_all``.
    Extracted (rather than inlined in the ``if``) so the rule can be unit-tested
    without reloading this settings module.
    """
    if interval_minutes <= 0:
        return None
    return {
        "task": "memory.consolidate_all",
        "schedule": timedelta(minutes=interval_minutes),
    }


_MEMORY_CONSOLIDATION_BEAT_ENTRY = _memory_consolidation_beat_entry(
    MEMORY_CONSOLIDATION_INTERVAL_MINUTES
)
if _MEMORY_CONSOLIDATION_BEAT_ENTRY is not None:
    CELERY_BEAT_SCHEDULE["memory-consolidate"] = _MEMORY_CONSOLIDATION_BEAT_ENTRY

# Issue #1578: the periodic quality-assessment sweep exists only while the
# feature is on and the cadence is positive. The task reads the flag again, so
# a beat row left over from an older deployment is inert.
if QUALITY_AUTO_ASSESS_ENABLED and QUALITY_AUTO_ASSESS_INTERVAL_MINUTES > 0:
    CELERY_BEAT_SCHEDULE["quality-auto-assess-sweep"] = {
        "task": "application.quality_auto_assess_sweep",
        "schedule": timedelta(minutes=QUALITY_AUTO_ASSESS_INTERVAL_MINUTES),
    }


def _artifact_summary_beat_entry(
    *, enabled: bool, tick_minutes: int, min_interval_minutes: int
) -> dict | None:
    """Return the beat entry for the periodic summary sweep, or ``None``.

    Issue #1793 (S5, spec §6.3). Three rules live here so they are testable
    without reloading this settings module:

    * the sweep only exists while its own flag is on,
    * a non-positive tick means "off" (no entry at all), and
    * a tick below the global minimum is clamped, never rejected — a 30-minute
      tick would make every run a no-op once the workspace interval floors at
      60 anyway.
    """
    if not enabled or tick_minutes <= 0:
        return None
    minutes = max(int(min_interval_minutes), int(tick_minutes))
    return {
        "task": "application.artifact_summary_sweep_tick",
        "schedule": timedelta(minutes=minutes),
    }


_ARTIFACT_SUMMARY_BEAT_ENTRY = _artifact_summary_beat_entry(
    enabled=ARTIFACT_SUMMARY_SWEEP_ENABLED,
    tick_minutes=ARTIFACT_SUMMARY_TICK_MINUTES,
    min_interval_minutes=ARTIFACT_SUMMARY_MIN_INTERVAL_MINUTES,
)
if _ARTIFACT_SUMMARY_BEAT_ENTRY is not None:
    CELERY_BEAT_SCHEDULE["artifact-summary-sweep"] = _ARTIFACT_SUMMARY_BEAT_ENTRY

# Issue #2738: bounded, idempotent reconcile until the artifact index is
# complete (or the exact gap is recorded). The task itself no-ops for the
# default pgvector backend.
if (
    ARTIFACT_INDEX_RECONCILE_ENABLED
    and ARTIFACT_INDEX_RECONCILE_INTERVAL_MINUTES > 0
):
    CELERY_BEAT_SCHEDULE["artifact-index-reconcile"] = {
        "task": "application.reconcile_artifact_index",
        "schedule": timedelta(minutes=ARTIFACT_INDEX_RECONCILE_INTERVAL_MINUTES),
        "kwargs": {"max_entities": ARTIFACT_INDEX_RECONCILE_BATCH},
    }

# S7.9: the retention sweep exists only while it is switched on and its cadence
# is positive (a non-positive interval would otherwise schedule a zero-length
# tick). The task re-reads the flag, so a beat row left over from an older
# deployment is inert rather than destructive.
if CHANGE_IMPACT_RETENTION_ENABLED and CHANGE_IMPACT_RETENTION_INTERVAL_MINUTES > 0:
    CELERY_BEAT_SCHEDULE["change-impact-retention"] = {
        "task": "application.purge_change_impact_runs",
        "schedule": timedelta(minutes=CHANGE_IMPACT_RETENTION_INTERVAL_MINUTES),
    }

# D-14: suggestion expiry (ADR-019 O9). Configurable cadence, switchable off.
if SUGGESTION_PURGE_ENABLED and SUGGESTION_PURGE_INTERVAL_MINUTES > 0:
    CELERY_BEAT_SCHEDULE["cleanup-expired-suggestions"] = {
        "task": "application.purge_expired_suggestions",
        "schedule": timedelta(minutes=SUGGESTION_PURGE_INTERVAL_MINUTES),
    }

# D-14: audit archive/purge. Switchable off; the schedule is cron-like.
if AUDIT_ARCHIVE_ENABLED:
    CELERY_BEAT_SCHEDULE["audit-monthly-archive"] = {
        "task": "audit.archive_lifecycle_manager",
        "schedule": crontab(
            day_of_month=str(AUDIT_ARCHIVE_DAY_OF_MONTH),
            hour=str(AUDIT_ARCHIVE_HOUR),
            minute=str(AUDIT_ARCHIVE_MINUTE),
        ),
    }


# Use database scheduler for Celery Beat (REQ-030)
# Requires django_celery_beat to be in INSTALLED_APPS and initialized with migrations
#
# Issue #2295: the project subclass records the ``celery_beat`` liveness
# heartbeat on every scheduler tick (see admin_ops/beat_scheduler.py), so beat
# liveness is proven by the beat process itself and cannot be starved by a
# worker queue backlog. It IS a ``DatabaseScheduler`` — only the heartbeat hook
# is added.
CELERY_BEAT_SCHEDULER = "admin_ops.beat_scheduler:HeartbeatDatabaseScheduler"

# ---------------------------------------------------------------------------
# Outbox — transaction binding and unbound-publish reporting (issue #1438)
# ---------------------------------------------------------------------------
# The outbox INSERT is inline in the mutation's transaction (SA-02), so the
# event and the mutation share one fate. That only holds when the *caller*
# has a transaction open: a service method without an ``@atomic_transaction``
# wrapper autocommits its outbox row, and the event is bound to no mutation.
# The bus counts that condition as ``outbox_unbound_publish_count`` and
# reports it once per process plus a periodic summary.

# Register an on_commit hook that nudges the outbox poller right after a
# mutating transaction commits. DEFAULT OFF: it is a pure LATENCY optimisation
# (the ≤5 s beat interval becomes ~0 s), NOT an atomicity mechanism — the
# INSERT stays inline (SA-02) and the subscriber dispatch already happens
# strictly after commit (SA-04). Enabling it costs one Celery message per
# mutating transaction, and with CELERY_TASK_ALWAYS_EAGER=True (the test
# settings) the poller would run inline inside the commit hook.
OUTBOX_DISPATCH_ON_COMMIT = False

# Number of unbound publishes between two compact summary lines. The first
# unbound publish of a process is always reported in full; every Nth one
# afterwards adds a summary line with the running count and the per-event-type
# breakdown. 0 disables the periodic summary (the first warning and the
# process-exit summary remain).
OUTBOX_UNBOUND_WARN_SUMMARY_INTERVAL = 1000

# Log ONE summary line for the unbound publishes seen in a process when the
# process exits. Without it a long-running worker would only ever show the
# first warning — the count would live exclusively in the counter and in the
# readiness payload.
OUTBOX_UNBOUND_SUMMARY_ON_EXIT = True

# Decay window of the unbound-publish counter, in seconds (default 24 h).
#
# The window is FIXED and starts at the FIRST increment: the counter key is
# created with this TTL when the first unbound publish of the window arrives
# and expires again TTL seconds later, so the count is forgotten even when no
# further publish happens.
#
# WHY a window at all: a monotonic counter can never clear, so a SINGLE
# pre-fix publish would keep ``/health/ready`` at ``status: "warning"``
# FOREVER. The signal would decay into alert fatigue, an operator could no
# longer tell "broken right now" from "broken once, weeks ago", and a
# dev/staging Redis that saw one pre-fix seed would stay permanently
# unhealthy. With a window a RESOLVED defect clears the readiness signal by
# itself — no manual reset, no stale alert.
#
# 0 disables the decay: the counter is then monotonic forever (the pre-window
# behaviour). The readiness advisory publishes the effective window as
# ``outbox_unbound_publish_window_seconds`` so the number can always be read
# in context.
OUTBOX_UNBOUND_COUNTER_TTL = 86400

# ---------------------------------------------------------------------------
# Reaction rules (SPEC-reaction-rules 4.5 and 4.6)
# ---------------------------------------------------------------------------
# Emergency switch: off means no rule is evaluated and every write runs as if
# the feature did not exist.
REACTION_RULES_ENABLED: bool = config("REACTION_RULES_ENABLED", default=True, cast=bool)
# Budgets of the synchronous write path. Exceeding one sets no value and warns.
REACTION_RULES_MAX_AGGREGATIONS: int = config(
    "REACTION_RULES_MAX_AGGREGATIONS", default=3, cast=int
)
REACTION_RULES_MAX_LINKED_ROWS: int = config(
    "REACTION_RULES_MAX_LINKED_ROWS", default=500, cast=int
)
REACTION_RULES_MAX_QUERIES: int = config(
    "REACTION_RULES_MAX_QUERIES", default=50, cast=int
)
# Stale-running recovery: a RUNNING reaction job untouched for this many
# seconds is requeued by the sweeper.
REACTION_RULES_RUNNING_STALE_SECONDS: int = config(
    "REACTION_RULES_RUNNING_STALE_SECONDS", default=900, cast=int
)

# ---------------------------------------------------------------------------
# Task Time Limits (P0 Fix: SYSTEMAUDIT_2026-08-27)
# ---------------------------------------------------------------------------
# Prevent hung LLM tasks from blocking the worker indefinitely. Derived from
# LLM_LONG_RUNNING_TIMEOUT (llm_adapter/timeouts.py) so a task can never be
# killed before the synchronous LLM call inside it could still answer.
# Soft limit (SigTerm) gives graceful shutdown; hard limit (SigKill) is the
# final backstop 20 s later.
# See dispatcher.py lines 26-27 for the env var documentation.
#
# The synchronous budget itself is read exactly once, earlier in this module
# (``LLM_LONG_RUNNING_TIMEOUT_SECONDS``, same ``LLM_LONG_RUNNING_TIMEOUT`` env
# var, same ``180`` default, same ``int`` cast). A second ``config()`` call
# here would be a duplicate derivation that can only ever drift out of sync,
# so the Celery envelope is built on the existing value instead.

# Global per-task timeout (applies to all tasks not explicitly routed).
# Both limits sit ABOVE the longest synchronous LLM budget: a workspace-wide
# call may run up to LLM_LONG_RUNNING_TIMEOUT (180 s), so a soft limit at or
# below it would SIGTERM a task that is still legitimately waiting on the
# provider. Individual tasks can override via task.apply_async(time_limit=...).
CELERY_TASK_SOFT_TIME_LIMIT: int = LLM_LONG_RUNNING_TIMEOUT_SECONDS + 20  # Soft: 200s
CELERY_TASK_TIME_LIMIT: int = LLM_LONG_RUNNING_TIMEOUT_SECONDS + 40  # Hard: 220s

# ---------------------------------------------------------------------------
# Cache — Redis-backed shared cache (REQ-033, DEEP_SYSTEM_ANALYSIS.md BE-2)
#
# Without an explicit CACHES setting Django falls back to LocMemCache, which is
# per-process and never synchronised between workers. That is the root cause of
# the four in-process caches becoming inconsistent under a multi-worker
# deployment. Configuring a shared Redis backend gives every worker one cache.
#
# Uses django.core.cache.backends.redis.RedisCache (built into Django 4.0+);
# no third-party django-redis dependency is required. A dedicated Redis logical
# database (db 1) is used so cache keys never collide with the Celery
# broker/result backend (db 0).
#
# WARNING — Multi-Worker Deployment Constraint (REQ-040, BE-9):
#   A shared cache backend removes the per-process split, but it does NOT by
#   itself guarantee consistency. Until the cache-invalidation strategy
#   (REQ-038 / BE-7, signal- or TTL-based post_save/post_delete invalidation)
#   is fully implemented, a stale entry written by one worker can remain visible
#   to others. Deployments with more than one worker MUST be treated as
#   potentially inconsistent until REQ-038 is closed. Do not scale beyond a
#   single worker for correctness-critical cached reads before then.
# ---------------------------------------------------------------------------
# REQ-057: _REDIS_PASSWORD is defined above (Celery section) because the
# Celery broker URLs are constructed first during module import.
_REDIS_PASSWORD_PART = f":{_REDIS_PASSWORD}@" if _REDIS_PASSWORD else ""
REDIS_URL: str = f"redis://{_REDIS_PASSWORD_PART}{_REDIS_HOST}:{_REDIS_PORT}/1"

# RES-01 (audit finding 030): bound the Redis cache client's socket operations.
#
# django.core.cache.backends.redis.RedisCache forwards CACHES["OPTIONS"] to the
# underlying ``redis.Redis``/connection pool. With no OPTIONS the client falls
# back to the OS TCP timeouts, which are minutes long — so when Redis is dead,
# dropping packets (connect) or frozen mid-command (read), every cache access on
# the request path blocked for that long before raising. The rate-limiting
# ``DynamicRateThrottle.allow_request`` is documented to fail *open* on a cache
# outage, but its ``except Exception`` can only fire once the socket actually
# raises: without these timeouts the request hung instead of reaching fail-open.
#
# ``socket_connect_timeout`` (2s) bounds the TCP handshake — the failure mode
# where a host/firewall silently drops packets, which no command timeout covers.
# ``socket_timeout`` (5s) bounds a *connected* server that stops answering
# (e.g. a frozen container process). Both defaults are three to four orders of
# magnitude above a healthy sibling-container round trip (sub-millisecond), so
# they cannot cause spurious fail-open under load, yet they cap the failure
# window at a few seconds instead of the OS default. Env-overridable for a
# remote/slow Redis (RES-01 rollback story: conservative default, tunable).
CACHE_SOCKET_CONNECT_TIMEOUT: float = config(
    "CACHE_SOCKET_CONNECT_TIMEOUT", default=2.0, cast=float
)
CACHE_SOCKET_TIMEOUT: float = config("CACHE_SOCKET_TIMEOUT", default=5.0, cast=float)

# RES-01 residual (AUD-030 / N3): ``socket_connect_timeout`` bounds the TCP
# handshake but NOT the ``socket.getaddrinfo`` call that precedes it, and that
# call has no timeout parameter. With Redis stopped, its Compose service name
# stops resolving and redis-py blocked ~3.85s *per cache op* — the throttle's
# documented fail-open never got the exception it waits for. ``pool_class``
# installs ``reqogniloom.bounded_dns`` (see that module) so every DNS lookup on
# the cache path runs in a thread bounded by ``CACHE_DNS_TIMEOUT`` and a failed
# target enters ``CACHE_UNHEALTHY_COOLDOWN`` so the request does not pay that
# budget once per cache key. Effects are central to the cache backend; the
# shipped 1.5s + 2s keeps a Redis-stop request comfortably inside the 8s
# acceptance. Env-overridable; a TLS (``rediss://``) deployment intentionally
# keeps redis-py's default connection class (SNI/hostname verification).
CACHE_DNS_TIMEOUT: float = config("CACHE_DNS_TIMEOUT", default=1.5, cast=float)
CACHE_UNHEALTHY_COOLDOWN: float = config(
    "CACHE_UNHEALTHY_COOLDOWN", default=2.0, cast=float
)
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,
        "OPTIONS": {
            "socket_connect_timeout": CACHE_SOCKET_CONNECT_TIMEOUT,
            "socket_timeout": CACHE_SOCKET_TIMEOUT,
            "pool_class": "reqogniloom.bounded_dns.BoundedRedisConnectionPool",
        },
    }
}

# ---------------------------------------------------------------------------
# ADR-014 (accepted) — import contract v2 + Idempotency-Key (INT-01)
#
# IMPORT_CONTRACT_V2 controls the import (CSV + ReqIF) response contract:
#   True (default): Phase 2 of the ADR-014 §5 deprecation window is active —
#         ``success = (counts.failed == 0)``, HTTP 200/207/422 per ADR-014 §2,
#         v2 envelope
#         (``contract``/``counts``/``items``/``idempotent_replay``/``request_id``)
#         plus the legacy keys kept additively during the deprecation window (§5).
#         The Idempotency-Key handling and the ReqIF ``entity_type`` check are
#         part of v2.
#   False: explicit opt-in rollback (Phase 1) to the pre-ADR response
#         (``success`` always True, HTTP 200, legacy keys only). Set
#         ``IMPORT_CONTRACT_V2=false`` for a consumer that has not migrated yet;
#         the legacy responses then advertise ``Deprecation``/``Sunset`` (§5).
#
# IMPORT_CONTRACT_SUNSET is the HTTP ``Sunset`` date advertised on the legacy
# (contract-off) import responses while that path is deprecated (ADR-014 §5).
# It equals the ADR frontmatter ``sunset`` value (2026-12-31); the view formats
# it as an HTTP-date via ``reqogniloom.health.sunset_header_value``.
#
# IMPORT_IDEMPOTENCY_TTL_HOURS is the replay window (ADR-014 §3, default 24 h);
# a Celery-beat task deletes expired records (see CELERY_BEAT_SCHEDULE).
# IMPORT_IDEMPOTENCY_MAX_KEYS_PER_TENANT bounds a tenant's replay store
# (ADR-014 §3/§7); the oldest-expiring keys are evicted first.
#
# IMPORT_FINGERPRINT_SECRET keys the HMAC-SHA-256 request fingerprint (ADR-014
# §7, decision D2a). Leave empty only in development: the fingerprint then
# derives a domain-separated key from SECRET_KEY (still keyed, never a plain
# SHA-256), and ``manage.py check`` emits ``application.W001`` advising an
# explicit secret in production. Rotating it (or SECRET_KEY) invalidates stored
# fingerprints — a bounded 409 window, see ``application.import_idempotency``.
# ---------------------------------------------------------------------------
IMPORT_CONTRACT_V2: bool = config("IMPORT_CONTRACT_V2", default=True, cast=bool)
IMPORT_CONTRACT_SUNSET: str = config("IMPORT_CONTRACT_SUNSET", default="2026-12-31")

# S4.2 / R2S-003 — MCP tool queries go through the Layer-2 facade
# (application.user_query_service / change_impact_service) instead of touching
# persistence.models directly. True (default): service-backed path; False: the
# legacy in-tool query path (kept for one release, rollback escape hatch).
MCP_SERVICE_BACKED_QUERIES: bool = config(
    "MCP_SERVICE_BACKED_QUERIES", default=True, cast=bool
)
IMPORT_IDEMPOTENCY_TTL_HOURS: int = config(
    "IMPORT_IDEMPOTENCY_TTL_HOURS", default=24, cast=int
)
IMPORT_IDEMPOTENCY_MAX_KEYS_PER_TENANT: int = config(
    "IMPORT_IDEMPOTENCY_MAX_KEYS_PER_TENANT", default=10000, cast=int
)
IMPORT_FINGERPRINT_SECRET: str = config(
    "IMPORT_FINGERPRINT_SECRET", default="", cast=str
)

# ---------------------------------------------------------------------------
# Tenant-Isolation placeholder — ADR-03
# In v1: single default tenant. v2-activation requires no data migration.
# TODO(ARCH-L1-011): Set DEFAULT_TENANT_ID via env once auth_tenancy is implemented.
# ---------------------------------------------------------------------------
DEFAULT_TENANT_ID: int = config("DEFAULT_TENANT_ID", default=1, cast=int)

# ---------------------------------------------------------------------------
# Logging — Structured JSON logging for observability (REQ-063)
# REQ-074: SQL query logging in DEBUG mode for visibility into N+1 queries.
# REQ-063: All environments use JSON format except DEBUG (verbose for local dev).
# Emits structured logs to console for container aggregation and analysis.
# ---------------------------------------------------------------------------
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "json": {
            "()": "pythonjsonlogger.json.JsonFormatter",
            # M4: Include request_id in every log line for distributed tracing.
            # The RequestIdMiddleware sets it in thread-local context via ContextVar;
            # the logging filter below injects it into every LogRecord.
            "format": "%(asctime)s %(name)s %(levelname)s %(request_id)s %(message)s",
        },
        "verbose": {
            "format": "{levelname} {asctime} {module} {request_id} {message}",
            "style": "{",
        },
    },
    "filters": {
        "request_id": {
            "()": "reqogniloom.middleware.RequestIdFilter",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose" if DEBUG else "json",
            "filters": ["request_id"],
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "django.db.backends": {
            "handlers": ["console"],
            "level": "DEBUG" if DEBUG else "WARNING",
            "propagate": False,
        },
        "reqogniloom": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "celery": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}

# ---------------------------------------------------------------------------
# Self-initialisation on first start (REQ-188)
# ---------------------------------------------------------------------------
# When True (production/dev default), the ``application`` app connects a
# ``post_migrate`` receiver that provisions the base admin, workspace and the
# default workflow/permission definitions on a fresh database — replacing the
# former dedicated ``bootstrap`` docker-compose service and the manual
# ``provision_workflow_definitions`` step. The receiver fires inside the
# single one-shot ``migrate`` container, so it runs exactly once per deploy
# with no cross-process race. Overridden to False in ``settings_test`` so the
# pytest suite (which builds its own fixtures and runs without
# SYSTEM_ADMIN_PASSWORD) is never provisioned implicitly.
SELF_INIT_ON_MIGRATE: bool = config("SELF_INIT_ON_MIGRATE", default=True, cast=bool)
