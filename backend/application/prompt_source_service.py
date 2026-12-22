"""COMP-AS-PSRC PromptSourceService — admin-managed git prompt libraries.

Issue #2265 made the prompt-template authority replaceable
(:mod:`application.prompt_source`), but only through ``PROMPT_SOURCE_*``
environment variables: attaching a prompt library needed shell access plus a
redeploy, and nothing about it was visible in the product. This service is the
database-backed half of that configuration — the single entry point behind the
admin REST surface ``/api/v1/system/prompt-sources/`` (Layer 2, ADR-01: the REST
layer never touches :class:`persistence.models.PromptGitSource` directly).

Layering
--------
``application.prompt_source`` stays **pure** (validation + git plumbing, no ORM)
and never names this module: ``ApplicationConfig.ready()`` installs
:func:`active_source_configs` as its configuration provider
(``prompt_source.register_active_config_provider``). That keeps the import edge
one-directional — a late import inside ``active_configs`` would still be an edge
and closed a module-level cycle (R2S-009) — while the runtime relationship is
unchanged: the resolver asks "which sources are active?", this module answers
from the database with the environment as fallback.

Precedence (deliberate, and visible in the UI)
---------------------------------------------
1. every **enabled** ``PromptGitSource`` row of the active tenant, ascending by
   ``priority`` then ``created_at``;
2. the ``PROMPT_SOURCE_*`` **environment** configuration — but only when the
   tenant has no enabled row.

Mixing both layers would make "why is this prompt different?" unanswerable: a
tenant either manages its libraries in the UI or inherits the deployment's
configuration. Whichever applies is reported by :meth:`PromptSourceService.list_sources`
as ``env_fallback``.

Security
--------
* Every method is admin-only (``_assert_permission(ctx, ROLE_ADMIN)``); prompt
  content is the canonical persistent prompt-injection vector (REQ-043).
* ``repo_url`` goes through :func:`~application.prompt_source.validate_remote_repo_url`
  (https-only, no credentials in the URL, SSRF guard) and ``ref`` through
  :func:`~application.prompt_source.validate_pinned_ref` (tag or SHA, never a
  branch) — on create *and* on update.
* The access token is Fernet-encrypted at rest, write-only at the API boundary
  and reaches git through ``GIT_CONFIG_*`` environment, never ``argv``.
* Every mutation and every connection test writes an audit entry; the token is
  never part of a payload, a response, an audit detail or a log line.

req_id: REQ-L2-PT-001, REQ-081
leaf_id: COMP-AS-PSRC
"""
from __future__ import annotations

import logging
import re
from typing import Any
from uuid import UUID

from django.db import DatabaseError, IntegrityError
from django.utils import timezone

from application.base import ServiceBase
from application.prompt_source import (
    MODE_GIT_PINNED,
    GitPinnedSource,
    PromptSourceConfig,
    PromptSourceConfigError,
    PromptSourceError,
    PromptSourceUnavailableError,
    clear_prompt_source_cache,
    default_cache_dir,
    get_prompt_source,
    validate_pinned_ref,
    validate_prompt_source_config,
    validate_remote_repo_url,
    validate_slot_name,
)
from auth_tenancy.context import AuthContext
from auth_tenancy.models import ROLE_ADMIN
from persistence.errors import NotFoundError, ValidationError
from persistence.models import PromptGitSource
from persistence.tenancy import TenantContext

logger = logging.getLogger(__name__)

#: Fields a client may write. ``auth_token`` is write-only; everything in
#: ``last_*`` is owned by :meth:`PromptSourceService.test_connection`.
WRITABLE_FIELDS: tuple[str, ...] = (
    "label",
    "repo_url",
    "ref",
    "path",
    "auth_token",
    "is_enabled",
    "priority",
)


#: ``scheme://userinfo@host`` — the only place a credential can hide in a git
#: error line. Matched loosely on purpose (any scheme, any userinfo shape).
_URL_CREDENTIALS_RE = re.compile(r"(?<=//)[^/@\s]+@")


def redact_url_credentials(text: str) -> str:
    """Return *text* with any ``userinfo@`` in a URL replaced by ``***@``.

    Defence in depth: the API already refuses a repository URL that carries
    credentials, so this can only ever fire for a row written outside the API.
    It costs one regex and removes the last path by which a secret could reach
    a persisted message or an audit detail.
    """
    return _URL_CREDENTIALS_RE.sub("***@", text or "")


def sanitize_failure_message(exc: PromptSourceError) -> str:
    """Return the message an admin may see for a failed source access.

    Security review, finding 1: a configuration error is the admin's own input
    echoed back ("ref is a branch", "URL is not https") and is safe and useful,
    so it is passed through redacted. A transport failure is different — git's
    stderr differentiates "repository does not exist" from "authentication
    failed" from "host unreachable", which turns the admin UI into an oracle
    about hosts and private repositories inside the deployment's network (the
    same reasoning that makes the SSRF guard worthwhile in the first place).
    The detailed line is therefore logged server-side and the UI gets one
    generic sentence.
    """
    redacted = redact_url_credentials(str(exc))
    if not isinstance(exc, PromptSourceUnavailableError):
        return redacted
    logger.warning("prompt_source: source access failed: %s", redacted)
    return (
        "PROMPT_SOURCE_UNAVAILABLE: the repository could not be read at the "
        "configured ref. Check the URL, the pin and the access token; the "
        "server log holds the detailed reason."
    )


def _timeout_seconds() -> float:
    from django.conf import settings  # noqa: PLC0415 - settings at call time

    return float(getattr(settings, "PROMPT_SOURCE_TIMEOUT_SECONDS", 30) or 30)


def config_for_row(row: PromptGitSource) -> PromptSourceConfig:
    """Return the :class:`PromptSourceConfig` a stored row describes.

    The result is **not** validated here — callers run it through
    :func:`validate_prompt_source_config` (directly or via ``get_prompt_source``)
    so a row that was written before a validation rule tightened still fails
    closed instead of being used. Because the config carries
    ``strict_remote=True``, that validation re-applies the full admin URL
    policy (https-only, no credentials in the URL, SSRF guard) to the stored
    URL at *resolution* time, not only when the row was written: a row created
    around the API — a shell, a fixture, a future importer — can therefore not
    be fetched at all (security review, finding 3).

    ``cache_namespace`` carries the owning tenant so the on-disk clone is never
    shared across tenants (security review, finding 2); the token fingerprint
    is mixed in by :meth:`PromptSourceConfig.cache_key` and by the cache path.

    ``PROMPT_SOURCE_ALLOW_LOCAL_DB_REPO`` turns the strict flag off. It exists
    for the test suite (and local experiments), which points rows at a local
    repository on purpose so the git plumbing can be exercised without a
    network. It defaults to ``False`` in every environment, production
    included, and is the only way a stored row may be anything but an https
    URL.
    """
    from django.conf import settings  # noqa: PLC0415 - settings at call time

    allow_local = bool(getattr(settings, "PROMPT_SOURCE_ALLOW_LOCAL_DB_REPO", False))
    return PromptSourceConfig(
        mode=MODE_GIT_PINNED,
        repo=row.repo_url,
        ref=row.ref,
        path=row.path,
        cache_dir=default_cache_dir(),
        timeout_seconds=_timeout_seconds(),
        auth_token=row.auth_token,
        cache_namespace=str(row.tenant_id),
        strict_remote=not allow_local,
    )


def active_source_configs() -> list[PromptSourceConfig]:
    """Return the prompt-source configurations in effect for the active tenant.

    Called by :func:`application.prompt_source.active_configs` through the
    provider registered in ``ApplicationConfig.ready()`` (see the module
    docstring). Falls back to the environment configuration when the
    tenant has no enabled row, when no tenant context is armed (a management
    command, a bootstrap path) or when the table is not available yet (a
    database without this migration — the resolver must keep working rather
    than break every prompt).
    """
    rows: list[PromptGitSource] = []
    if TenantContext.is_set():
        try:
            rows = list(
                PromptGitSource.objects.filter(is_enabled=True).order_by(
                    "priority", "created_at"
                )
            )
        except DatabaseError:  # pragma: no cover - pre-migration safety net
            logger.warning(
                "prompt_source: PromptGitSource is not queryable; falling back "
                "to the PROMPT_SOURCE_* environment configuration.",
                exc_info=True,
            )
            rows = []
    if rows:
        return [config_for_row(row) for row in rows]
    return [PromptSourceConfig.from_django_settings()]


class PromptSourceService(ServiceBase):
    """Admin CRUD, connection test and library access for git prompt sources."""

    # -- helpers ---------------------------------------------------------

    def _admin(self, ctx: AuthContext) -> None:
        self._assert_permission(ctx, ROLE_ADMIN)
        self._set_tenant_context(ctx)

    def _get_row(self, source_id: UUID) -> PromptGitSource:
        try:
            return PromptGitSource.objects.get(pk=source_id)
        except PromptGitSource.DoesNotExist as exc:
            raise NotFoundError(f"Prompt source {source_id} does not exist.") from exc

    @staticmethod
    def _source_for(row: PromptGitSource) -> GitPinnedSource:
        """Return the git source object for *row* (validated, never ``None``).

        ``get_prompt_source`` returns ``None`` only for ``mode=builtin``, which
        a stored row can never be; the explicit check keeps that invariant a
        loud failure instead of an ``AttributeError`` further down.
        """
        source = get_prompt_source(config_for_row(row))
        if not isinstance(source, GitPinnedSource):  # pragma: no cover - invariant
            raise PromptSourceConfigError(
                f"Prompt source {row.label!r} does not describe a git repository."
            )
        return source

    @staticmethod
    def serialize(row: PromptGitSource) -> dict[str, Any]:
        """Return the secret-free wire form of one row.

        ``auth_token_is_set`` is the only thing a reader ever learns about the
        token — the ciphertext never leaves the database and the plaintext never
        leaves the process.
        """
        return {
            "id": str(row.id),
            "label": row.label,
            "repo_url": row.repo_url,
            "ref": row.ref,
            "path": row.path,
            "is_enabled": row.is_enabled,
            "priority": row.priority,
            "auth_token_is_set": bool(row.auth_token_encrypted),
            "last_checked_at": (
                row.last_checked_at.isoformat() if row.last_checked_at else None
            ),
            "last_check_ok": row.last_check_ok,
            "last_check_message": row.last_check_message,
            "last_resolved_sha": row.last_resolved_sha or "",
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "modified_at": row.modified_at.isoformat() if row.modified_at else None,
        }

    def _apply(self, row: PromptGitSource, data: dict[str, Any]) -> None:
        """Validate and apply the writable subset of *data* onto *row*."""
        if "label" in data:
            label = str(data["label"] or "").strip()
            if not label:
                raise ValidationError({"label": "A label is required."})
            row.label = label[:100]
        if "repo_url" in data:
            row.repo_url = validate_remote_repo_url(str(data["repo_url"] or ""))
        if "ref" in data:
            # Raises PromptSourceRefError (a ValidationError) for a branch
            # pointer, a malformed ref or an empty value — identical rules to
            # the env-driven path, so a pin stays a pin on both halves.
            validate_pinned_ref(str(data["ref"] or ""))
            row.ref = str(data["ref"]).strip()
        if "path" in data:
            row.path = str(data["path"] or "slots/").strip() or "slots/"
        if "is_enabled" in data:
            row.is_enabled = bool(data["is_enabled"])
        if "priority" in data:
            try:
                row.priority = int(data["priority"])
            except (TypeError, ValueError) as exc:
                raise ValidationError(
                    {"priority": "Priority must be an integer."}
                ) from exc
        if "auth_token" in data:
            # An explicit empty string clears the stored token (that is how the
            # UI removes a credential); omitting the key leaves it untouched.
            row.auth_token = str(data["auth_token"] or "")
        # Normalise the whole thing through the same validator the resolver
        # uses, so an unusable combination is rejected at write time instead of
        # at the next prompt resolution.
        normalised = validate_prompt_source_config(config_for_row(row))
        row.path = normalised.path

    # -- read ------------------------------------------------------------

    def list_sources(self, ctx: AuthContext) -> dict[str, Any]:
        """Return this tenant's sources plus which layer is actually in effect.

        ``env_fallback`` carries the secret-free description of the
        ``PROMPT_SOURCE_*`` configuration and whether it is active — without it
        an admin cannot tell why prompts resolve from git although the list is
        empty (or why their rows are what the deployment now ignores).
        """
        self._admin(ctx)
        rows = list(PromptGitSource.objects.order_by("priority", "created_at"))
        env_description: dict[str, Any]
        try:
            from application.prompt_source import describe_config  # noqa: PLC0415

            env_description = describe_config()
            env_error = None
        except PromptSourceError as exc:
            # A broken deployment configuration must be visible here, not only
            # in a 500 at the next prompt resolution.
            env_description = {"mode": "invalid"}
            env_error = str(exc)
        has_enabled = any(row.is_enabled for row in rows)
        return {
            "sources": [self.serialize(row) for row in rows],
            "env_fallback": {
                **env_description,
                "is_active": not has_enabled,
                "error": env_error,
            },
        }

    def get_source(self, ctx: AuthContext, source_id: UUID) -> dict[str, Any]:
        """Return one source (secret-free)."""
        self._admin(ctx)
        return self.serialize(self._get_row(source_id))

    # -- write -----------------------------------------------------------

    def create_source(self, ctx: AuthContext, data: dict[str, Any]) -> dict[str, Any]:
        """Create a source from the writable subset of *data*."""
        self._admin(ctx)
        payload = {k: v for k, v in data.items() if k in WRITABLE_FIELDS}
        for required in ("label", "repo_url", "ref"):
            if not str(payload.get(required) or "").strip():
                raise ValidationError({required: f"'{required}' is required."})
        row = PromptGitSource(tenant_id=ctx.tenant_id)
        self._apply(row, payload)
        try:
            row.save()
        except IntegrityError as exc:
            raise ValidationError(
                {"label": f"A prompt source named {row.label!r} already exists."}
            ) from exc
        clear_prompt_source_cache()
        self._audit(
            ctx,
            "create",
            "PromptGitSource",
            row.id,
            details={"label": row.label, "repo_url": row.repo_url, "ref": row.ref},
        )
        return self.serialize(row)

    def update_source(
        self, ctx: AuthContext, source_id: UUID, data: dict[str, Any]
    ) -> dict[str, Any]:
        """Apply the writable subset of *data* to an existing source."""
        self._admin(ctx)
        row = self._get_row(source_id)
        payload = {k: v for k, v in data.items() if k in WRITABLE_FIELDS}
        self._apply(row, payload)
        try:
            row.save()
        except IntegrityError as exc:
            raise ValidationError(
                {"label": f"A prompt source named {row.label!r} already exists."}
            ) from exc
        clear_prompt_source_cache()
        self._audit(
            ctx,
            "update",
            "PromptGitSource",
            row.id,
            details={
                "label": row.label,
                "repo_url": row.repo_url,
                "ref": row.ref,
                # Report only *that* the token changed, never the value.
                "auth_token_changed": "auth_token" in payload,
            },
        )
        return self.serialize(row)

    def delete_source(self, ctx: AuthContext, source_id: UUID) -> None:
        """Delete a source. Prompt templates already published stay untouched."""
        self._admin(ctx)
        row = self._get_row(source_id)
        label = row.label
        row.delete()
        clear_prompt_source_cache()
        self._audit(
            ctx, "delete", "PromptGitSource", source_id, details={"label": label}
        )

    # -- connectivity / library ------------------------------------------

    def test_connection(self, ctx: AuthContext, source_id: UUID) -> dict[str, Any]:
        """Resolve the pin and list the library, recording the outcome.

        Never raises for an unreachable repository: "it does not work and this
        is why" is the *answer* of this endpoint, not an error. A configuration
        error (branch pin, non-https URL) is reported the same way, so the admin
        sees one consistent result shape. The message is the first stderr line
        of git, which carries the repository URL. The API refuses a URL with
        userinfo, so that line cannot contain a credential — but the message is
        additionally run through :func:`redact_url_credentials`, because a row
        written outside the API (a fixture, a shell session, a future importer)
        is not bound by that rule and this string is persisted and shown.

        Transport failures are collapsed to one generic sentence by
        :func:`sanitize_failure_message` (the detail goes to the server log);
        configuration failures keep their specific, actionable wording.
        """
        self._admin(ctx)
        row = self._get_row(source_id)
        ok = True
        message = ""
        sha = ""
        slot_names: list[str] = []
        try:
            source = self._source_for(row)
            slot_names = sorted(source.slot_names())
            sha = source.resolved_sha()
        except PromptSourceError as exc:
            ok = False
            message = sanitize_failure_message(exc)
        else:
            message = f"{len(slot_names)} prompt(s) at {row.ref}"
        row.last_checked_at = timezone.now()
        row.last_check_ok = ok
        row.last_check_message = message[:1000]
        row.last_resolved_sha = sha
        row.save(
            update_fields=[
                "last_checked_at",
                "last_check_ok",
                "last_check_message",
                "last_resolved_sha",
                "modified_at",
            ]
        )
        self._audit(
            ctx,
            "update",
            "PromptGitSource",
            row.id,
            change_reason="prompt source connection test",
            details={"ok": ok, "sha": sha, "slot_count": len(slot_names)},
        )
        return {
            "ok": ok,
            "message": message,
            "sha": sha,
            "slot_names": slot_names,
            "source": self.serialize(row),
        }

    def list_library_slots(
        self, ctx: AuthContext, source_id: UUID
    ) -> list[dict[str, Any]]:
        """Return every prompt the source offers, with provenance.

        Bodies are **not** included: the listing is a directory read
        (``git ls-tree``), while every body would be one ``git show`` per slot.
        :meth:`read_library_slot` fetches a single body on demand.

        Raises:
            PromptSourceError: The source is misconfigured or unreachable — the
                caller must see that instead of an empty library.
        """
        self._admin(ctx)
        row = self._get_row(source_id)
        source = self._source_for(row)
        names = sorted(source.slot_names())
        return [{"name": name, "source_id": str(row.id)} for name in names]

    def read_library_slot(
        self, ctx: AuthContext, source_id: UUID, slot_name: str
    ) -> dict[str, Any]:
        """Return one library prompt body plus its provenance (ref + SHA)."""
        self._admin(ctx)
        row = self._get_row(source_id)
        name = validate_slot_name(slot_name)
        source = self._source_for(row)
        resolved = source.read_slot(name)
        if resolved is None:
            raise NotFoundError(
                f"The prompt library {row.label!r} has no prompt named {name!r}."
            )
        return {
            "name": name,
            "content": resolved.content,
            "provenance": resolved.provenance.as_dict(),
        }

    def import_library_slot(
        self,
        ctx: AuthContext,
        source_id: UUID,
        slot_name: str,
        *,
        workspace_id: UUID | None = None,
    ) -> dict[str, Any]:
        """Publish a library prompt as an editable template version.

        Resolution already prefers a database row over a source, so an import is
        a deliberate *fork*: the library body becomes a normal, editable
        ``PromptTemplate`` version in the chosen scope and stops tracking the
        library. That is the point — "use it, then edit it" is exactly what the
        built-in editor is for; without the import the only way to edit a
        library prompt was to retype it.

        The imported body is additionally run through the static prompt
        validator (security review, finding 5). The result is **advisory**: it
        is returned as ``findings`` and never blocks the import, because the
        body is admin-chosen content that the admin can edit right afterwards.
        What it buys is that a foreign prompt arrives with its unknown
        placeholders, contract mismatches and injection-shaped markers already
        named, instead of failing silently at render time. A validator failure
        must not break the import either, hence the broad except.
        """
        from application.prompt_validation_service import (  # noqa: PLC0415
            PromptValidationService,
        )
        from application.settings_service import SettingsService  # noqa: PLC0415

        self._admin(ctx)
        library = self.read_library_slot(ctx, source_id, slot_name)
        findings: list[dict[str, Any]] = []
        try:
            validation = PromptValidationService().validate_static(
                ctx,
                slot_name=library["name"],
                content=library["content"],
                workspace_id=workspace_id,
            )
            findings = list(validation.get("findings") or [])
        except Exception:  # noqa: BLE001 - advisory only, never blocks
            logger.warning(
                "prompt_source: static validation of imported slot %r failed; "
                "importing without advisory findings.",
                library["name"],
                exc_info=True,
            )
        state = SettingsService().set_prompt_slot(
            ctx,
            name=library["name"],
            content=library["content"],
            workspace_id=workspace_id,
        )
        # Audited against the *source* row, not the published template: the
        # template version has its own audit entry from the publish path, and
        # what is interesting here is "which library was copied from, at which
        # SHA" — the provenance that the published row no longer carries.
        self._audit(
            ctx,
            "update",
            "PromptGitSource",
            source_id,
            change_reason="imported from prompt library",
            details={
                "slot": library["name"],
                "provenance": library["provenance"],
                "workspace_id": str(workspace_id) if workspace_id else None,
            },
        )
        return {
            "slot": state,
            "imported_from": library["provenance"],
            "findings": findings,
        }


__all__ = [
    "PromptSourceService",
    "redact_url_credentials",
    "sanitize_failure_message",
    "WRITABLE_FIELDS",
    "active_source_configs",
    "config_for_row",
]
