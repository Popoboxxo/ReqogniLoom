"""Pluggable prompt-template source (issue #2265).

Before this module a prompt slot could only be resolved from the database
(``PromptTemplate``) or from the factory text compiled into
``application.prompt_slots``. Issue #2265 asks for one replaceable layer with
three operating modes so an operator can move the template authority out of
the tool without a code deploy:

===============  ==========================================================
Mode             Behaviour
===============  ==========================================================
``builtin``      Factory text in code (the historical behaviour, default).
``git-pinned``   Read-only templates from a git ref that **must** be an
                 explicit tag or commit SHA. A branch name (``main``) is a
                 moving pointer and is refused as a configuration error.
``local``        A directory of ``<slot>.md`` files for operator overrides.
===============  ==========================================================

Resolution order (implemented in
:func:`application.prompt_resolver.try_resolve_template`, documented here
because this module supplies the middle two levels):

1. active **workspace** ``PromptTemplate`` row,
2. active **tenant-global** ``PromptTemplate`` row,
3. the configured **source** (``git-pinned`` or ``local``),
4. the **factory** default from ``application.prompt_slots``.

Steps 1–2 are unchanged; under ``mode=builtin`` step 3 is skipped entirely, so
the default deployment behaves exactly as before.

Provenance contract
-------------------
Every resolved slot carries a :class:`TemplateProvenance` describing where the
body came from: ``kind`` (``workspace`` | ``global`` | ``git-pinned`` | ``local`` |
``factory``), plus — where applicable — the configured ``ref``, the resolved
commit ``sha``, the ``path`` inside the source and the ``version`` of a
database row. :meth:`TemplateProvenance.label` renders the short form the UI
shows (``git@v1.4.2``, ``factory``, ``workspace``); :meth:`as_dict` is the wire
form used by the REST slot serializer and the MCP ``prompt_template.get``
envelope. A git-sourced slot therefore always reports both the requested ref
**and** the immutable SHA it resolved to (issue #2265 AC: "Export/Anzeige des
effektiven Prompts enthält den SHA").

Failure behaviour
-----------------
The source fails **closed**:

* invalid configuration (unknown mode, missing pin, branch-shaped ref, a
  ``local`` mode without a directory) raises :class:`PromptSourceConfigError`
  — during settings import as an ``ImproperlyConfigured`` startup error, and
  again defensively at every resolution;
* an unreachable repository, a ref that does not resolve to a tag/SHA, a git
  binary that is missing or a timeout raises
  :class:`PromptSourceUnavailableError`.

Neither falls back to the factory text: silently serving a different prompt
than the configured source is exactly the provenance-free stale behaviour the
issue forbids (requirement 4). A slot that the source simply does not contain
is different — a source may legitimately override only *some* slots — and
falls through to the next documented level (step 4).

Security notes
--------------
All git access goes through :func:`_run_git`, which

* passes an **argument list** to ``subprocess.run`` (never ``shell=True``),
  so a repo URL, ref or slot name can never be interpreted by a shell;
* only ever issues read-only plumbing/porcelain (``rev-parse``, ``show``,
  ``ls-tree``, ``cat-file``, and ``init``/``fetch`` into a private cache for
  remote URLs) — there is no command execution from template content;
* validates the ref before it reaches ``git``: no leading ``-`` (option
  injection), no whitespace/control characters, no ``..``/``@{``/glob
  metacharacters, no ``refs/heads/`` and no well-known mutable branch name;
* resolves non-SHA refs exclusively as ``refs/tags/<name>``, so a ref is a tag
  or nothing — a branch that happens to share the name is never picked up;
* validates the slot name (:func:`validate_slot_name`) so it cannot escape the
  configured directory (no ``/``, ``..`` or absolute paths);
* runs with ``GIT_TERMINAL_PROMPT=0`` and a timeout, so a credential prompt or
  a hung remote fails instead of blocking a request thread;
* passes an optional auth token through git's environment-based config
  (``GIT_CONFIG_*``) rather than the command line, so it does not appear in
  ``ps`` output. Tokens must never be embedded in ``PROMPT_SOURCE_REPO``.

req_id: REQ-L2-PT-001
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from persistence.errors import ValidationError

logger = logging.getLogger(__name__)

#: The three operating modes (issue #2265 §"eine Quelle, drei Betriebsarten").
MODE_BUILTIN = "builtin"
MODE_GIT_PINNED = "git-pinned"
MODE_LOCAL = "local"

MODES: tuple[str, ...] = (MODE_BUILTIN, MODE_GIT_PINNED, MODE_LOCAL)

#: ``git`` is accepted as a short alias for ``git-pinned``.
_MODE_ALIASES: dict[str, str] = {MODE_GIT_PINNED: MODE_GIT_PINNED, "git": MODE_GIT_PINNED}

#: Ref names that are branch pointers by convention. They are rejected in
#: ``git-pinned`` mode even if a tag of the same name happened to exist,
#: because "pin to main" is never reproducible (issue #2265 §"Warum Pflicht-Ref").
_MUTABLE_REF_NAMES: frozenset[str] = frozenset(
    {"main", "master", "head", "develop", "development", "dev", "trunk", "latest"}
)

#: Full object name (SHA-1 and SHA-256 repositories).
_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$|^[0-9a-fA-F]{64}$")

#: Characters git's own ``check-ref-format`` forbids in a ref; ``..``, a
#: leading ``-`` and ``@{`` are checked separately for a clearer message.
_INVALID_REF_CHARS = re.compile(r"[\s\x00-\x1f~^:?*\[\\]")

_SLOT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

#: File extension of a slot body inside a source (issue #2265: ``slots/<name>.md``).
SLOT_SUFFIX = ".md"

#: Default relative directory inside the source.
DEFAULT_SOURCE_PATH = "slots/"

#: Upper bound for one prompt body read out of a source (security review,
#: finding 4). A prompt is prose: the largest factory template is a few
#: kilobytes, so 256 KiB is two orders of magnitude of headroom while still
#: bounding what a foreign repository can make the process allocate.
MAX_SLOT_BYTES = 256 * 1024


class PromptSourceError(ValidationError):
    """Base class for prompt-source failures (fail closed, never silent).

    ``code`` is a stable machine-readable identifier (the issue names
    ``PROMPT_SOURCE_REF_REQUIRED``); a subclass default can be overridden per
    instance so one exception type can carry the precise cause.
    """

    code = "PROMPT_SOURCE_ERROR"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code


class PromptSourceConfigError(PromptSourceError):
    """The configured source is invalid — a deployment/configuration error."""

    code = "PROMPT_SOURCE_INVALID_CONFIG"


class PromptSourceRefError(PromptSourceConfigError):
    """The configured ref is missing, malformed or not a pin.

    ``code`` carries the stable identifier the issue names, e.g.
    ``PROMPT_SOURCE_REF_REQUIRED`` for ``mode=git-pinned`` without a ref.
    """

    code = "PROMPT_SOURCE_REF_INVALID"


class PromptSourceUnavailableError(PromptSourceError):
    """The source exists but cannot be read (network, git, bad ref)."""

    code = "PROMPT_SOURCE_UNAVAILABLE"


@dataclass(frozen=True)
class TemplateProvenance:
    """Where one resolved template body came from.

    Attributes:
        kind:    ``workspace`` | ``global`` | ``git-pinned`` | ``local`` | ``factory``.
        ref:     The ref as configured (only ``git-pinned``).
        sha:     The immutable commit the ref resolved to (only ``git-pinned``) —
                 this is what makes a rendered prompt reproducible.
        path:    File path inside the source (``git``/``local``).
        version: ``PromptTemplate.version`` of the winning database row.
    """

    kind: str
    ref: str | None = None
    sha: str | None = None
    path: str | None = None
    version: int | None = None

    def label(self) -> str:
        """Return the short human-readable origin shown next to a prompt."""
        if self.kind == MODE_GIT_PINNED:
            return f"git@{self.ref}" if self.ref else "git"
        if self.kind == "local":
            return f"local:{self.path}" if self.path else "local"
        return self.kind

    def as_dict(self) -> dict[str, Any]:
        """Return the wire form used by the REST/MCP prompt endpoints."""
        return {
            "kind": self.kind,
            "ref": self.ref,
            "sha": self.sha,
            "path": self.path,
            "version": self.version,
            "label": self.label(),
        }


@dataclass(frozen=True)
class ResolvedTemplate:
    """A template body together with the provenance of its origin."""

    content: str
    provenance: TemplateProvenance


@dataclass(frozen=True)
class PromptSourceConfig:
    """Deployment-level prompt-source configuration (env-driven).

    Built from Django settings by :meth:`from_django_settings`; tests construct
    it directly, which is also why the pure validation below takes an explicit
    instance instead of reading global state.
    """

    mode: str = MODE_BUILTIN
    repo: str = ""
    ref: str = ""
    path: str = DEFAULT_SOURCE_PATH
    local_dir: str = ""
    cache_dir: str = ""
    timeout_seconds: float = 30.0
    auth_token: str = field(default="", repr=False)
    #: Isolation namespace for the on-disk bare cache (security review,
    #: finding 2). The cache used to be keyed by repository URL alone, so two
    #: tenants configuring the same private repository shared one clone — the
    #: second tenant read objects the first one's credential had fetched,
    #: without ever proving it may. Callers that configure a source on behalf
    #: of a principal (``prompt_source_service.config_for_row``) put the
    #: tenant id here; the token fingerprint is mixed in on top, so a revoked
    #: or changed credential also starts from an empty cache.
    cache_namespace: str = ""
    #: ``True`` for a configuration that came from an admin-editable row
    #: (security review, finding 3). It makes the stricter admin URL policy
    #: (https-only, no credentials, SSRF guard) run again at *resolution* time,
    #: not only when the row was written — a row written around the API (shell,
    #: fixture, a future importer) must fail closed rather than be fetched.
    strict_remote: bool = False

    @classmethod
    def from_django_settings(cls) -> "PromptSourceConfig":
        """Build the configuration from the active Django settings."""
        from django.conf import settings

        def _get(name: str, default: Any) -> Any:
            return getattr(settings, name, default)

        return cls(
            mode=str(_get("PROMPT_SOURCE_MODE", MODE_BUILTIN)),
            repo=str(_get("PROMPT_SOURCE_REPO", "")),
            ref=str(_get("PROMPT_SOURCE_REF", "")),
            path=str(_get("PROMPT_SOURCE_PATH", DEFAULT_SOURCE_PATH)),
            local_dir=str(_get("PROMPT_SOURCE_LOCAL_DIR", "")),
            cache_dir=str(_get("PROMPT_SOURCE_CACHE_DIR", "")),
            timeout_seconds=float(_get("PROMPT_SOURCE_TIMEOUT_SECONDS", 30)),
            auth_token=str(_get("PROMPT_SOURCE_AUTH_TOKEN", "")),
        )

    def token_fingerprint(self) -> str:
        """Return a short, non-reversible identity of the auth token."""
        if not self.auth_token:
            return ""
        return hashlib.sha256(self.auth_token.encode()).hexdigest()[:12]

    def cache_key(self) -> tuple[str, ...]:
        """Return a hashable identity for source caching (token excluded)."""
        return (
            self.mode,
            self.repo,
            self.ref,
            self.path,
            self.local_dir,
            self.cache_dir,
            str(self.timeout_seconds),
            self.token_fingerprint(),
            self.cache_namespace,
            "strict" if self.strict_remote else "",
        )


# ---------------------------------------------------------------------------
# Validation (pure; used by settings import and by every resolution)
# ---------------------------------------------------------------------------


def normalize_mode(raw: str) -> str:
    """Return the canonical mode for *raw*.

    Raises:
        PromptSourceConfigError: The value is not one of the three modes.
    """
    mode = (raw or "").strip().lower()
    mode = _MODE_ALIASES.get(mode, mode)
    if mode not in MODES:
        raise PromptSourceConfigError(
            f"PROMPT_SOURCE_MODE must be one of {', '.join(MODES)}; got {raw!r}."
        )
    return mode


def validate_slot_name(slot_name: str) -> str:
    """Validate a slot name used as a file name inside a source.

    Slot names may contain dots (``interview.protocol.Risk``) but never a path
    separator, so a name can not escape the configured source directory.

    Raises:
        PromptSourceError: The name is empty or contains path characters.
    """
    name = (slot_name or "").strip()
    if not name or not _SLOT_NAME_RE.match(name):
        raise PromptSourceError(
            f"Invalid prompt slot name {slot_name!r}: only letters, digits, "
            "'.', '_' and '-' are allowed (no path separators)."
        )
    return name


def validate_pinned_ref(ref: str) -> tuple[str, str]:
    """Validate a ``git-pinned`` ref and return ``(kind, revspec)``.

    ``kind`` is ``"sha"`` or ``"tag"``. ``revspec`` is what is handed to git:
    the bare SHA, or ``refs/tags/<name>`` for a tag — a non-SHA ref is resolved
    as a tag **only**, so a branch pointer can never be used as a pin.

    Raises:
        PromptSourceRefError: The ref is missing, branch-shaped, ambiguous or
            malformed. ``code`` distinguishes ``PROMPT_SOURCE_REF_REQUIRED``
            from ``PROMPT_SOURCE_REF_INVALID``.
    """
    candidate = (ref or "").strip()
    if not candidate:
        raise PromptSourceRefError(
            "PROMPT_SOURCE_REF_REQUIRED: mode=git-pinned requires an explicit "
            "tag or commit SHA (a git branch name is not a valid pin).",
            code="PROMPT_SOURCE_REF_REQUIRED",
        )
    if candidate.startswith("-"):
        raise PromptSourceRefError(
            f"Invalid PROMPT_SOURCE_REF {ref!r}: a ref may not start with '-'.",
            code="PROMPT_SOURCE_REF_INVALID",
        )
    if len(candidate) > 255:
        raise PromptSourceRefError(
            "Invalid PROMPT_SOURCE_REF: a ref may not exceed 255 characters.",
            code="PROMPT_SOURCE_REF_INVALID",
        )
    if "refs/heads/" in candidate:
        raise PromptSourceRefError(
            f"PROMPT_SOURCE_REF_INVALID: {ref!r} is a branch reference; "
            "mode=git-pinned requires a tag or commit SHA.",
            code="PROMPT_SOURCE_REF_INVALID",
        )
    if (
        _INVALID_REF_CHARS.search(candidate)
        or ".." in candidate
        or "@{" in candidate
        or candidate.endswith(".")
        or candidate.endswith(".lock")
        or candidate.endswith("/")
    ):
        raise PromptSourceRefError(
            f"Invalid PROMPT_SOURCE_REF {ref!r}: not a valid git ref name.",
            code="PROMPT_SOURCE_REF_INVALID",
        )

    if _SHA_RE.match(candidate):
        return "sha", candidate.lower()

    tag = candidate[len("refs/tags/") :] if candidate.startswith("refs/tags/") else candidate
    if not tag or tag in {".", ".."}:
        raise PromptSourceRefError(
            f"Invalid PROMPT_SOURCE_REF {ref!r}: empty tag name.",
            code="PROMPT_SOURCE_REF_INVALID",
        )
    if tag.lower() in _MUTABLE_REF_NAMES:
        raise PromptSourceRefError(
            f"PROMPT_SOURCE_REF_INVALID: {ref!r} is a mutable branch pointer, "
            "not a pin. Use an explicit tag (e.g. v1.4.2) or a commit SHA.",
            code="PROMPT_SOURCE_REF_INVALID",
        )
    return "tag", f"refs/tags/{tag}"


def _normalize_source_path(raw: str) -> str:
    """Return a safe, ``/``-terminated relative directory inside a source."""
    path = (raw or DEFAULT_SOURCE_PATH).strip().replace("\\", "/")
    if path.startswith("/") or path.startswith("~"):
        raise PromptSourceConfigError(
            f"PROMPT_SOURCE_PATH must be relative to the repository root; got {raw!r}."
        )
    parts = [part for part in path.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise PromptSourceConfigError(
            f"PROMPT_SOURCE_PATH may not contain '..': {raw!r}."
        )
    if not parts:
        raise PromptSourceConfigError(
            "PROMPT_SOURCE_PATH must name a directory inside the source."
        )
    return "/".join(parts) + "/"


def validate_prompt_source_config(config: PromptSourceConfig) -> PromptSourceConfig:
    """Validate *config* and return the normalised equivalent.

    Pure (no I/O, no network): safe to call while Django is importing settings.

    Raises:
        PromptSourceConfigError: The mode, ref or required fields are invalid.
    """
    mode = normalize_mode(config.mode)
    if mode == MODE_BUILTIN:
        return PromptSourceConfig(mode=mode, timeout_seconds=config.timeout_seconds)

    if mode == MODE_LOCAL:
        if not (config.local_dir or "").strip():
            raise PromptSourceConfigError(
                "PROMPT_SOURCE_LOCAL_DIR is required when PROMPT_SOURCE_MODE=local."
            )
        return PromptSourceConfig(
            mode=mode,
            local_dir=config.local_dir.strip(),
            timeout_seconds=config.timeout_seconds,
        )

    # mode == git-pinned
    repo = (config.repo or "").strip()
    if not repo:
        raise PromptSourceConfigError(
            "PROMPT_SOURCE_REPO is required when PROMPT_SOURCE_MODE=git-pinned."
        )
    if repo.startswith("-"):
        # Never let a repo value be parsed as a git option.
        raise PromptSourceConfigError(
            f"PROMPT_SOURCE_REPO may not start with '-' (got {repo!r})."
        )
    # ``ext::<command>`` is a git transport that executes an arbitrary command
    # (security review, finding 6). It has no legitimate use here and is
    # refused for BOTH halves of the configuration — the environment one
    # included, where it would otherwise be the one transport a
    # deployment-level typo could turn into code execution.
    if repo_protocol(repo) == "ext":
        raise PromptSourceConfigError(
            "PROMPT_SOURCE_REPO may not use the 'ext::' transport (it executes "
            "an arbitrary command)."
        )
    if config.strict_remote:
        # Finding 3 / NEU-2: re-run the admin URL policy at resolution time, so
        # a row written around the API cannot be fetched at all. Deliberately
        # UNCONDITIONAL: a local path is not "not a URL and therefore
        # harmless", it is a read of the container's filesystem through an
        # admin-editable field (``/proc/self/environ`` is a git-less path, but
        # ``/srv/anything/.git`` is not). The strict half accepts https URLs
        # and nothing else.
        validate_remote_repo_url(repo)
    validate_pinned_ref(config.ref)
    if config.timeout_seconds <= 0:
        raise PromptSourceConfigError(
            "PROMPT_SOURCE_TIMEOUT must be a positive number of seconds."
        )
    cache_dir = (config.cache_dir or "").strip()
    if _looks_like_url(config.repo) and not cache_dir:
        raise PromptSourceConfigError(
            "PROMPT_SOURCE_CACHE_DIR is required when PROMPT_SOURCE_REPO is a "
            "remote URL (a pinned remote repository is cached locally)."
        )
    return PromptSourceConfig(
        mode=mode,
        repo=repo,
        ref=config.ref.strip(),
        path=_normalize_source_path(config.path),
        cache_dir=cache_dir,
        timeout_seconds=config.timeout_seconds,
        auth_token=config.auth_token,
        cache_namespace=config.cache_namespace,
        strict_remote=config.strict_remote,
    )


def _looks_like_url(repo: str) -> bool:
    """Return whether *repo* is a remote URL rather than a local path."""
    value = (repo or "").strip()
    return "://" in value or bool(re.match(r"^[\w.-]+@[\w.-]+:", value))


# ---------------------------------------------------------------------------
# Admin-configured (database) sources — stricter than the env-driven path
# ---------------------------------------------------------------------------


def default_cache_dir() -> str:
    """Return the cache directory for an admin-configured remote source.

    ``PROMPT_SOURCE_CACHE_DIR`` wins when the operator set it (then both halves
    of the configuration share one cache). Otherwise a process-stable directory
    below the system temp dir is used: an admin configuring a repository in the
    UI has no way to pick a writable path inside the container, and requiring
    one would make the feature unusable without a redeploy — the very coupling
    this configuration surface removes.
    """
    from django.conf import settings  # noqa: PLC0415 - settings at call time

    configured = str(getattr(settings, "PROMPT_SOURCE_CACHE_DIR", "") or "").strip()
    if configured:
        return configured
    return str(Path(tempfile.gettempdir()) / "reqogniloom-prompt-source-cache")


def validate_remote_repo_url(raw_url: str) -> str:
    """Validate an **admin-supplied** repository URL and return it normalised.

    This is deliberately stricter than the env-driven path
    (:func:`validate_prompt_source_config`, which still accepts a local path or
    an ssh remote, because an operator with shell access could read those files
    anyway):

    * **https only.** ``http`` is refused (a prompt library is fetched with a
      bearer token and steers every later LLM call — it must not travel in the
      clear), ``ssh``/``git@`` is refused (it would use the container's own
      deploy key, an authority the admin never granted), ``file://`` and bare
      local paths are refused (arbitrary local-repository read).
    * **No userinfo.** ``https://token@host/x.git`` would put the credential
      into git's ``argv``, its stderr and every log line that echoes the URL.
      The token belongs in the dedicated, encrypted field.
    * **SSRF guard.** The host must resolve to a public address, reusing the
      central policy in :mod:`llm_adapter.url_guard` (admins are
      ``PROMPT_SOURCE_ALLOW_PRIVATE_REPO`` / ``PROMPT_SOURCE_ALLOWED_HOSTS``
      away from an internal mirror, the same escape hatches the LLM base URL
      has). Note the documented DNS-rebinding residual risk there.

    Raises:
        PromptSourceConfigError: The URL is empty, not https, carries
            credentials, or points at a non-public address.
    """
    from django.conf import settings  # noqa: PLC0415 - settings at call time

    from llm_adapter.url_guard import (  # noqa: PLC0415 - avoid import cycle
        UnsafeOutboundUrlError,
        validate_outbound_url,
    )

    url = (raw_url or "").strip()
    if not url:
        raise PromptSourceConfigError(
            "PROMPT_SOURCE_REPO_INVALID: a repository URL is required.",
            code="PROMPT_SOURCE_REPO_INVALID",
        )
    parts = urlsplit(url)
    if parts.scheme.lower() != "https":
        raise PromptSourceConfigError(
            "PROMPT_SOURCE_REPO_INVALID: a configured prompt library must be an "
            "https:// URL (ssh, git, file and local paths are not accepted).",
            code="PROMPT_SOURCE_REPO_INVALID",
        )
    if parts.username or parts.password or "@" in (parts.netloc.split("/")[0]):
        raise PromptSourceConfigError(
            "PROMPT_SOURCE_REPO_INVALID: the URL must not contain credentials. "
            "Use the separate access-token field — a token in the URL leaks "
            "into git's process arguments and error output.",
            code="PROMPT_SOURCE_REPO_INVALID",
        )
    if not parts.hostname:
        raise PromptSourceConfigError(
            "PROMPT_SOURCE_REPO_INVALID: the URL must contain a host.",
            code="PROMPT_SOURCE_REPO_INVALID",
        )
    allowed_hosts = str(
        getattr(settings, "PROMPT_SOURCE_ALLOWED_HOSTS", "") or ""
    ).split(",")
    try:
        validate_outbound_url(
            url,
            allowed_hosts=allowed_hosts,
            allow_private=bool(
                getattr(settings, "PROMPT_SOURCE_ALLOW_PRIVATE_REPO", False)
            ),
            purpose="prompt library",
        )
    except UnsafeOutboundUrlError as exc:
        raise PromptSourceConfigError(
            f"PROMPT_SOURCE_REPO_INVALID: {exc}",
            code="PROMPT_SOURCE_REPO_INVALID",
        ) from exc
    return url


# ---------------------------------------------------------------------------
# git plumbing (argument list only, never a shell)
# ---------------------------------------------------------------------------


def _run_git(
    args: list[str],
    *,
    timeout: float,
    extra_env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one git command read-only and return its completed process.

    ``args`` is an argument **list**; ``shell=True`` is never used, so template
    content/refs can never be interpreted by a shell. A non-zero exit is
    returned to the caller (it decides whether that means "slot absent" or a
    real failure); a missing binary or a timeout raises
    :class:`PromptSourceUnavailableError` because neither can be a legitimate
    "slot does not exist" answer.

    Args:
        args:      git arguments (without the leading ``git``).
        timeout:   Wall-clock budget in seconds.
        extra_env: Additional environment (e.g. token-backed git config).
    """
    env = {
        # Never block on a credential prompt; never read an operator's global or
        # system git config (url rewrites, credential helpers, hooks).
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "LC_ALL": "C",
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
    }
    if extra_env:
        env.update(extra_env)
    try:
        return subprocess.run(
            # ``-c http.followRedirects=false`` (security review, finding 1):
            # without it git follows an HTTP redirect, which turns a validated
            # public URL into an unvalidated one *after* the SSRF check ran —
            # the redirect target could be an internal address. A redirect now
            # fails the fetch instead. Harmless for the local-repository calls,
            # which never speak HTTP.
            ["git", "--no-pager", "-c", "http.followRedirects=false", *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:  # pragma: no cover - env dependent
        raise PromptSourceUnavailableError(
            "PROMPT_SOURCE_UNAVAILABLE: the 'git' executable is not available "
            "in this runtime, so the configured git-pinned prompt source "
            "cannot be read."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise PromptSourceUnavailableError(
            f"PROMPT_SOURCE_UNAVAILABLE: git did not answer within "
            f"{timeout:g}s while reading the prompt source."
        ) from exc


def _first_line(text: str, limit: int = 300) -> str:
    """Return the first non-empty line of *text*, truncated for messages."""
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:limit]
    return ""


def repo_protocol(repo: str) -> str:
    """Return the single git transport *repo* needs (``""`` for a local path).

    Used to pin ``GIT_ALLOW_PROTOCOL`` to exactly one transport per operation
    (security review, finding 6): with it set, git refuses every other
    transport — notably ``ext::`` (arbitrary command execution) and the helper
    protocols — even if a redirect, a url-rewrite or a future code path tried
    to reach for one.
    """
    value = (repo or "").strip()
    # git's "transport::address" form (``ext::<command>``, ``http::<url>``) —
    # checked BEFORE the URL form, because ``http::https://host/p.git`` is the
    # transport ``http`` with a URL as its address, not a plain https URL.
    transport = re.match(r"^([A-Za-z][\w.+-]*)::", value)
    if transport:
        return transport.group(1).lower()
    if "://" in value:
        return urlsplit(value).scheme.lower()
    if re.match(r"^[\w.-]+@[\w.-]+:", value):
        return "ssh"
    return ""


def _auth_env(config: PromptSourceConfig) -> dict[str, str]:
    """Return git config env carrying the optional HTTP auth token.

    Uses git's ``GIT_CONFIG_COUNT``/``GIT_CONFIG_KEY_n`` mechanism (git >= 2.31)
    so the secret stays out of ``argv`` (and therefore out of ``ps`` output).

    The header is bound to the configured URL (``http.<url>.extraHeader``)
    rather than set globally (security review, finding 1): a global
    ``http.extraHeader`` is sent to *every* host git talks to in that process,
    so one redirect or url-rewrite would hand the token to a third party. With
    the url-scoped form the credential only travels to the configured
    repository.
    """
    if not config.auth_token:
        return {}
    scope = (config.repo or "").strip()
    key = f"http.{scope}.extraHeader" if "://" in scope else "http.extraHeader"
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": key,
        "GIT_CONFIG_VALUE_0": f"Authorization: Bearer {config.auth_token}",
    }


def _remote_env(config: PromptSourceConfig) -> dict[str, str]:
    """Return the environment for a git call that may touch the network."""
    env = dict(_auth_env(config))
    protocol = repo_protocol(config.repo)
    if protocol:
        env["GIT_ALLOW_PROTOCOL"] = protocol
    return env


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------


class _BaseSource:
    """Common contract: read one slot, enumerate slots."""

    kind = ""

    def read_slot(self, slot_name: str) -> ResolvedTemplate | None:
        """Return the slot body plus provenance, or ``None`` if absent."""
        raise NotImplementedError

    def slot_names(self) -> set[str]:
        """Return every slot name the source currently offers."""
        raise NotImplementedError


class LocalDirSource(_BaseSource):
    """Operator-provided directory of ``<slot>.md`` override files."""

    kind = MODE_LOCAL

    def __init__(self, config: PromptSourceConfig) -> None:
        self.config = config

    def _root(self) -> Path:
        root = Path(self.config.local_dir).expanduser()
        if not root.is_dir():
            raise PromptSourceUnavailableError(
                f"PROMPT_SOURCE_UNAVAILABLE: PROMPT_SOURCE_LOCAL_DIR "
                f"{self.config.local_dir!r} is not a readable directory."
            )
        return root

    def _slot_path(self, root: Path, slot_name: str) -> Path:
        return root / f"{validate_slot_name(slot_name)}{SLOT_SUFFIX}"

    def read_slot(self, slot_name: str) -> ResolvedTemplate | None:
        root = self._root()
        path = self._slot_path(root, slot_name)
        try:
            # Same bound as the git source (security review, finding 4) — the
            # directory may be a mounted volume the application does not own.
            size = path.stat().st_size
            if size > MAX_SLOT_BYTES:
                raise PromptSourceUnavailableError(
                    f"PROMPT_SOURCE_UNAVAILABLE: local prompt template {path} "
                    f"is {size} bytes, which exceeds the {MAX_SLOT_BYTES}-byte "
                    "limit for a prompt body."
                )
            content = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise PromptSourceUnavailableError(
                f"PROMPT_SOURCE_UNAVAILABLE: cannot read local prompt "
                f"template {path}: {exc}"
            ) from exc
        return ResolvedTemplate(
            content=content,
            provenance=TemplateProvenance(
                kind=self.kind,
                path=f"{self.config.local_dir.rstrip('/')}/{path.name}",
            ),
        )

    def slot_names(self) -> set[str]:
        root = self._root()
        try:
            return {
                entry.stem
                for entry in root.glob(f"*{SLOT_SUFFIX}")
                if entry.is_file() and _SLOT_NAME_RE.match(entry.stem)
            }
        except OSError as exc:  # pragma: no cover - permission edge
            raise PromptSourceUnavailableError(
                f"PROMPT_SOURCE_UNAVAILABLE: cannot list {root}: {exc}"
            ) from exc


class GitPinnedSource(_BaseSource):
    """Read-only templates from a git ref pinned to a tag or commit SHA."""

    kind = MODE_GIT_PINNED

    def __init__(self, config: PromptSourceConfig) -> None:
        self.config = config
        ref_kind, revspec = validate_pinned_ref(config.ref)
        self._ref_kind = ref_kind
        self._revspec = revspec
        self._resolved: tuple[Path, str] | None = None

    # -- repository access ------------------------------------------------

    def _cache_path(self) -> Path:
        """Return the bare cache directory for this *configuration*.

        The digest covers the repository URL **plus** the isolation namespace
        (tenant) **plus** a fingerprint of the auth token (security review,
        finding 2). Keyed by URL alone, two tenants pointing at the same
        private repository shared one clone: the second one would read objects
        that the first one's credential had fetched, without its own credential
        ever being used — and a revoked token kept working as long as the cache
        survived. With all three in the key, a different tenant or a different
        credential starts from an empty cache and must fetch (and therefore
        authenticate) on its own.
        """
        identity = "\0".join(
            (
                self.config.repo,
                self.config.cache_namespace,
                self.config.token_fingerprint(),
            )
        )
        digest = hashlib.sha256(identity.encode()).hexdigest()[:16]
        return Path(self.config.cache_dir).expanduser() / f"prompt-source-{digest}.git"

    def _fetch_refspec(self) -> str:
        if self._ref_kind == "tag":
            tag = self._revspec[len("refs/tags/") :]
            return f"+refs/tags/{tag}:refs/tags/{tag}"
        return self._revspec

    def _repository(self) -> Path:
        """Return the local repository to read from, preparing a remote cache."""
        repo = self.config.repo
        if not _looks_like_url(repo):
            path = Path(repo).expanduser()
            if not path.is_dir():
                raise PromptSourceUnavailableError(
                    f"PROMPT_SOURCE_UNAVAILABLE: PROMPT_SOURCE_REPO {repo!r} "
                    "is neither an existing local repository nor a remote URL."
                )
            probe = _run_git(
                ["-C", str(path), "rev-parse", "--git-dir"],
                timeout=self.config.timeout_seconds,
            )
            if probe.returncode != 0:
                raise PromptSourceUnavailableError(
                    f"PROMPT_SOURCE_UNAVAILABLE: PROMPT_SOURCE_REPO {repo!r} "
                    "is not a git repository."
                )
            return path

        cache = self._cache_path()
        if not (cache / "HEAD").exists():
            self._prepare_cache(cache)
        else:
            # An existing cache is NOT trusted just because it looks like a
            # repository (security review, NEU-1): the default cache root lives
            # under the system temp directory, where another local user could
            # have pre-created the directory (its name is a digest, but a
            # digest is not a secret) and planted objects or a hooks directory.
            # Ownership plus mode is the cheap check that the clone is ours.
            self._assert_cache_is_ours(cache.parent)
            self._assert_cache_is_ours(cache)
        return cache

    def _assert_cache_is_ours(self, path: Path) -> None:
        """Fail closed unless *path* is owned by this process and mode 0700.

        Only the cache root and the clone itself are checked, never their
        ancestors: the system temp directory is world-writable by design
        (mode 1777), which is exactly why the two levels below it must be
        private.
        """
        try:
            info = path.stat()
        except OSError as exc:
            raise PromptSourceUnavailableError(
                f"PROMPT_SOURCE_UNAVAILABLE: cannot inspect the prompt-source "
                f"cache {path}: {exc}"
            ) from exc
        if info.st_uid != os.getuid():
            raise PromptSourceUnavailableError(
                f"PROMPT_SOURCE_UNAVAILABLE: the prompt-source cache {path} "
                "is owned by another user; refusing to read it. Point "
                "PROMPT_SOURCE_CACHE_DIR at a directory this process owns."
            )
        if info.st_mode & 0o077:
            raise PromptSourceUnavailableError(
                f"PROMPT_SOURCE_UNAVAILABLE: the prompt-source cache {path} "
                "is accessible to other local users; refusing to read it. "
                "Expected mode 0700."
            )

    def _prepare_cache(self, cache: Path) -> None:
        """Create a bare cache and fetch exactly the pinned ref (depth 1)."""
        try:
            # 0o700 (security review, finding 7): the cache holds the prompt
            # bodies of a private repository and lives under a world-writable
            # temp directory by default. Only the application user may read it.
            # ``mode`` applies to directories this call creates; an existing
            # one keeps its permissions, which is why the leaf is chmod-ed
            # below as well.
            cache.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError as exc:
            raise PromptSourceUnavailableError(
                f"PROMPT_SOURCE_UNAVAILABLE: cannot create cache directory "
                f"{cache.parent}: {exc}"
            ) from exc
        # The parent may have existed already (possibly created by someone
        # else, with a loose mode): check it before writing a clone into it.
        self._assert_cache_is_ours(cache.parent)
        init = _run_git(
            ["init", "--bare", "--quiet", str(cache)],
            timeout=self.config.timeout_seconds,
        )
        if init.returncode != 0:
            raise PromptSourceUnavailableError(
                "PROMPT_SOURCE_UNAVAILABLE: cannot initialise the prompt-source "
                f"cache: {_first_line(init.stderr)}"
            )
        try:
            cache.chmod(0o700)
        except OSError:  # pragma: no cover - platform/permission dependent
            logger.warning(
                "prompt_source: could not restrict permissions of the cache "
                "directory %s; it may be readable by other local users.",
                cache,
            )
        self._fetch(cache)

    def _fetch(self, cache: Path) -> None:
        fetch = _run_git(
            [
                "-C",
                str(cache),
                "fetch",
                "--quiet",
                "--depth",
                "1",
                self.config.repo,
                self._fetch_refspec(),
            ],
            timeout=self.config.timeout_seconds,
            extra_env=_remote_env(self.config),
        )
        if fetch.returncode != 0:
            raise PromptSourceUnavailableError(
                "PROMPT_SOURCE_UNAVAILABLE: cannot fetch the pinned prompt "
                f"source ref {self.config.ref!r} from {self.config.repo!r}: "
                f"{_first_line(fetch.stderr)}"
            )

    def _resolve(self) -> tuple[Path, str]:
        """Resolve the configured pin to ``(repository, commit SHA)`` once."""
        if self._resolved is not None:
            return self._resolved
        repo = self._repository()
        sha = self._rev_parse(repo)
        if sha is None and _looks_like_url(self.config.repo):
            # A stale/incomplete cache: refresh once, then fail closed.
            self._fetch(repo)
            sha = self._rev_parse(repo)
        if sha is None:
            what = "tag" if self._ref_kind == "tag" else "commit"
            raise PromptSourceUnavailableError(
                f"PROMPT_SOURCE_UNAVAILABLE: PROMPT_SOURCE_REF {self.config.ref!r} "
                f"does not resolve to a {what} in {self.config.repo!r}. A branch "
                "name is not a valid pin; use an explicit tag or commit SHA."
            )
        self._resolved = (repo, sha)
        return self._resolved

    def resolved_sha(self) -> str:
        """Return the immutable commit SHA the configured pin resolves to.

        Public counterpart of :meth:`_resolve` for callers that only need the
        identity of the pin (the admin "test connection" action reports it), so
        they do not have to reach into the private resolution cache.

        Raises:
            PromptSourceUnavailableError: The pin cannot be resolved.
        """
        _repo, sha = self._resolve()
        return sha

    def _rev_parse(self, repo: Path) -> str | None:
        proc = _run_git(
            [
                "-C",
                str(repo),
                "rev-parse",
                "--verify",
                "--quiet",
                f"{self._revspec}^{{commit}}",
            ],
            timeout=self.config.timeout_seconds,
            extra_env=_remote_env(self.config),
        )
        if proc.returncode != 0:
            return None
        return proc.stdout.strip() or None

    # -- slot access ------------------------------------------------------

    def _slot_path(self, slot_name: str) -> str:
        return f"{self.config.path}{validate_slot_name(slot_name)}{SLOT_SUFFIX}"

    def _assert_slot_size(self, repo: Path, sha: str, path: str) -> None:
        """Refuse a blob larger than :data:`MAX_SLOT_BYTES` before reading it.

        Security review, finding 4: ``git show`` streams the whole blob into
        memory, so a repository the operator does not control could answer a
        prompt request with a multi-hundred-megabyte file. ``cat-file -s``
        answers the size from the object header alone (no blob content), which
        makes the check cost one cheap call and keeps the failure a clean
        ``PROMPT_SOURCE_UNAVAILABLE`` instead of an OOM.

        A missing object is NOT an error here: the caller distinguishes
        "absent slot" from "unreadable source", so this method stays silent and
        lets ``git show`` produce that answer.
        """
        proc = _run_git(
            ["-C", str(repo), "cat-file", "-s", f"{sha}:{path}"],
            timeout=self.config.timeout_seconds,
        )
        if proc.returncode != 0:
            return
        raw = (proc.stdout or "").strip()
        if not raw.isdigit():  # pragma: no cover - git always prints a number
            return
        size = int(raw)
        if size > MAX_SLOT_BYTES:
            raise PromptSourceUnavailableError(
                f"PROMPT_SOURCE_UNAVAILABLE: prompt template {path!r} at "
                f"{self.config.ref!r} is {size} bytes, which exceeds the "
                f"{MAX_SLOT_BYTES}-byte limit for a prompt body."
            )

    def read_slot(self, slot_name: str) -> ResolvedTemplate | None:
        repo, sha = self._resolve()
        path = self._slot_path(slot_name)
        self._assert_slot_size(repo, sha, path)
        proc = _run_git(
            ["-C", str(repo), "show", f"{sha}:{path}"],
            timeout=self.config.timeout_seconds,
        )
        if proc.returncode != 0:
            stderr = proc.stderr or ""
            # "path '...' does not exist in '<sha>'" means the source simply
            # does not override this slot; every other failure (bad object,
            # broken repository) is a real source failure.
            if "does not exist" in stderr:
                return None
            raise PromptSourceUnavailableError(
                "PROMPT_SOURCE_UNAVAILABLE: cannot read prompt template "
                f"{path!r} at {self.config.ref!r} ({sha[:12]}): "
                f"{_first_line(stderr)}"
            )
        return ResolvedTemplate(
            content=proc.stdout,
            provenance=TemplateProvenance(
                kind=self.kind,
                ref=self.config.ref,
                sha=sha,
                path=path,
            ),
        )

    def slot_names(self) -> set[str]:
        repo, sha = self._resolve()
        proc = _run_git(
            [
                "-C",
                str(repo),
                "ls-tree",
                "--name-only",
                sha,
                "--",
                self.config.path,
            ],
            timeout=self.config.timeout_seconds,
        )
        if proc.returncode != 0:
            raise PromptSourceUnavailableError(
                "PROMPT_SOURCE_UNAVAILABLE: cannot list prompt templates at "
                f"{self.config.ref!r} ({sha[:12]}): {_first_line(proc.stderr)}"
            )
        names: set[str] = set()
        for line in proc.stdout.splitlines():
            entry = line.strip()
            if not entry.endswith(SLOT_SUFFIX):
                continue
            stem = entry.rsplit("/", 1)[-1][: -len(SLOT_SUFFIX)]
            if _SLOT_NAME_RE.match(stem):
                names.add(stem)
        return names


# ---------------------------------------------------------------------------
# Public resolver API
# ---------------------------------------------------------------------------

_SOURCE_CACHE: dict[tuple[str, ...], _BaseSource] = {}


def clear_prompt_source_cache() -> None:
    """Drop cached source objects (tests and configuration reloads)."""
    _SOURCE_CACHE.clear()


def get_prompt_source(config: PromptSourceConfig | None = None) -> _BaseSource | None:
    """Return the configured source, or ``None`` for ``mode=builtin``.

    The validated config is keyed into a process cache: a git pin is immutable
    by construction and a local directory is re-read on every call, so caching
    the *object* (not any content) is safe and avoids re-validating per slot.

    Raises:
        PromptSourceConfigError: Invalid configuration.
    """
    raw = config if config is not None else PromptSourceConfig.from_django_settings()
    validated = validate_prompt_source_config(raw)
    if validated.mode == MODE_BUILTIN:
        return None
    key = validated.cache_key()
    source = _SOURCE_CACHE.get(key)
    if source is None:
        factory = LocalDirSource if validated.mode == MODE_LOCAL else GitPinnedSource
        source = factory(validated)
        _SOURCE_CACHE[key] = source
    return source


#: The database-backed configuration provider, installed at app-ready time.
#:
#: This module stays **pure** (validation plus git plumbing, no ORM), so it must
#: not name ``application.prompt_source_service``: a late import inside
#: :func:`active_configs` still is an import edge and made
#: ``prompt_source -> prompt_source_service -> prompt_validation_service ->
#: prompt_resolver -> prompt_source`` a module-level cycle
#: (``tests/test_architecture_contracts.py``, R2S-009). The dependency is
#: inverted instead: the service registers itself from
#: ``ApplicationConfig.ready()``, the same ready()-time indirection
#: ``persistence.domain_model_registry`` uses to keep Layer 1 free of Layer 2
#: import edges.
_ACTIVE_CONFIG_PROVIDER: Callable[[], list[PromptSourceConfig]] | None = None


def register_active_config_provider(
    provider: Callable[[], list[PromptSourceConfig]] | None,
) -> None:
    """Install the callable :func:`active_configs` delegates to.

    Called once from ``ApplicationConfig.ready()`` with
    :func:`application.prompt_source_service.active_source_configs`. Re-registering
    replaces the provider (a test may install a stub and restore it with
    ``None``).
    """
    global _ACTIVE_CONFIG_PROVIDER  # noqa: PLW0603 - single process-wide hook
    _ACTIVE_CONFIG_PROVIDER = provider


def active_configs() -> list[PromptSourceConfig]:
    """Return the configurations in effect for the **active tenant**.

    Two layers, database first:

    1. every enabled :class:`persistence.models.PromptGitSource` row of the
       active tenant, in ``priority`` order — the admin-managed libraries;
    2. the ``PROMPT_SOURCE_*`` environment configuration, but **only** when the
       tenant has no enabled row. The environment stays the deployment-level
       fallback (issue #2265) and must not silently shadow, or be shadowed by,
       a configuration an admin can see in the UI.

    A deployment that configured nothing returns a single ``builtin`` config,
    i.e. the historical behaviour.

    Layer 1 is served by the provider registered at app-ready time (see
    :func:`register_active_config_provider`). Without it — the Django app
    registry is not populated, e.g. during settings import — only the
    environment configuration can be known, which is the same answer the
    provider gives for a tenant without an enabled row.
    """
    provider = _ACTIVE_CONFIG_PROVIDER
    if provider is None:
        return [PromptSourceConfig.from_django_settings()]
    return provider()


def resolve_from_source(
    slot_name: str, config: PromptSourceConfig | None = None
) -> ResolvedTemplate | None:
    """Return the slot from the configured source(s), or ``None``.

    With an explicit *config* exactly that one source is consulted. Without one
    every configuration from :func:`active_configs` is tried in order and the
    first source that **contains** the slot wins; a configured-but-silent source
    (the slot is simply absent) falls through to the next one.

    ``None`` therefore means: no source is configured, or none of them contains
    this slot. Both fall through to the factory default in the caller.

    Raises:
        PromptSourceConfigError:    Invalid configuration.
        PromptSourceUnavailableError: A source cannot be read — the caller must
            surface this, never fall back to a different prompt. A later source
            is NOT tried as a substitute: serving a different prompt than the
            configured one is exactly the provenance-free behaviour issue #2265
            forbids.
    """
    if config is not None:
        source = get_prompt_source(config)
        return None if source is None else source.read_slot(slot_name)
    for candidate in active_configs():
        source = get_prompt_source(candidate)
        if source is None:
            continue
        resolved = source.read_slot(slot_name)
        if resolved is not None:
            return resolved
    return None


def source_slot_names(config: PromptSourceConfig | None = None) -> set[str]:
    """Return every slot name the configured source(s) offer (empty for builtin).

    Without an explicit *config* the union over every active configuration is
    returned (see :func:`active_configs`).
    """
    if config is not None:
        source = get_prompt_source(config)
        return set() if source is None else source.slot_names()
    names: set[str] = set()
    for candidate in active_configs():
        source = get_prompt_source(candidate)
        if source is not None:
            names |= source.slot_names()
    return names


def describe_config(config: PromptSourceConfig | None = None) -> dict[str, Any]:
    """Return a secret-free description of the effective configuration.

    Used by the admin surface/tests to prove *which* source is active without
    ever echoing the auth token.
    """
    validated = validate_prompt_source_config(
        config if config is not None else PromptSourceConfig.from_django_settings()
    )
    return {
        "mode": validated.mode,
        "repo": validated.repo or None,
        "ref": validated.ref or None,
        "path": validated.path if validated.mode == MODE_GIT_PINNED else None,
        "local_dir": validated.local_dir or None,
        "cache_dir": validated.cache_dir or None,
        "auth_configured": bool(validated.auth_token),
    }


__all__ = [
    "MAX_SLOT_BYTES",
    "MODE_BUILTIN",
    "MODE_GIT_PINNED",
    "MODE_LOCAL",
    "MODES",
    "active_configs",
    "default_cache_dir",
    "repo_protocol",
    "validate_remote_repo_url",
    "GitPinnedSource",
    "LocalDirSource",
    "PromptSourceConfig",
    "PromptSourceConfigError",
    "PromptSourceError",
    "PromptSourceRefError",
    "PromptSourceUnavailableError",
    "ResolvedTemplate",
    "TemplateProvenance",
    "clear_prompt_source_cache",
    "describe_config",
    "get_prompt_source",
    "normalize_mode",
    "register_active_config_provider",
    "resolve_from_source",
    "source_slot_names",
    "validate_pinned_ref",
    "validate_prompt_source_config",
    "validate_slot_name",
]
