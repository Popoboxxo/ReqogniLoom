"""
Build/version metadata endpoint — exposes the deployed git commit.

Lets an operator/admin verify which commit is actually running in a given
container without shelling in, by comparing ``GET /api/v1/version/`` against
the release they expect to be live.

Sits alongside ``health.py`` (both are lightweight, infrastructure-facing
endpoints rather than domain resources), but is wired under ``/api/v1/`` as a
DRF ``APIView`` — like ``LoginView`` — so it is public (``AllowAny``) without
requiring a Bearer token/tenant context, and is non-sensitive build metadata.
"""
from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path
from typing import Any

from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

logger = logging.getLogger(__name__)

# Placeholder surfaced when neither the APP_VERSION env var nor the root
# VERSION file yields a usable value.
_UNKNOWN = "unknown"


def _find_version_file() -> Path | None:
    """Locate the repo-root ``VERSION`` file in both supported layouts.

    Host: ``<repo>/backend/reqogniloom/version.py`` — the repo root is an
    ancestor. Container: ``/app/reqogniloom/version.py`` — ``backend/`` *is*
    ``/app``, so the repo root is not an ancestor at all; the file is only
    reachable when it is mounted there (``deploy/docker-compose.override.yml``
    binds ``./VERSION`` to ``/app/VERSION`` for the dev stack).

    Walking the ancestors instead of a fixed ``parents[2]`` keeps both layouts
    honest. The fixed three-level path used to land on ``/VERSION`` inside
    Docker, so this endpoint reported ``unknown`` even when the file was
    mounted while the tool-manifest generator (which already probes ancestors)
    found it (#2310) — two resolvers, two answers for the same build.
    """
    for ancestor in Path(__file__).resolve().parents:
        candidate = ancestor / "VERSION"
        if candidate.is_file():
            return candidate
    return None


def _resolve_commit_sha() -> str:
    """Resolve the running git commit SHA.

    Resolution order:
    1. ``GIT_COMMIT_SHA`` env var — stamped at Docker build time. This is the
       authoritative source for a real deployed container, which typically
       ships no ``.git`` directory.
    2. ``git rev-parse HEAD`` against the repo — dev-convenience fallback for
       local/non-container runs where ``.git`` happens to be present.
    3. The literal string ``"unknown"``.
    """
    # REQ-158: "unknown" is the docker-compose default for GIT_COMMIT_SHA and
    # must be treated as "not set" so the git rev-parse fallback below runs
    # instead of surfacing the literal placeholder to the UI.
    env_sha = os.environ.get("GIT_COMMIT_SHA")
    if env_sha and env_sha != "unknown":
        return env_sha.strip()

    try:
        result = subprocess.run(  # noqa: S603, S607 - fixed args, no shell, no user input
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2,
            check=True,
        )
        sha = result.stdout.strip()
        if sha:
            return sha
    except Exception as exc:  # noqa: BLE001 - any git/OS failure just falls back
        logger.debug("git rev-parse HEAD unavailable: %s", exc)

    return "unknown"


def _resolve_app_version() -> str:
    """Resolve the human-facing application (release) version.

    Resolution order:
    1. ``APP_VERSION`` env var — stamped at Docker build time from the root
       ``VERSION`` file. Authoritative for a real deployed container, which
       ships no repo root. ``"unknown"`` (the docker-compose default) is
       treated as "not set" so the file fallback below runs instead.
    2. The repo-root ``VERSION`` file, read directly — dev-convenience fallback
       for local/non-container runs, and for the dev container (where the
       compose override mounts the file at ``/app/VERSION``). The file is
       located by walking the module's ancestors, so host and container layouts
       resolve without a hard-coded depth.
    3. The literal string ``"unknown"``.

    A missing/unreadable/empty VERSION file never crashes the endpoint: it logs
    a warning and falls back to the placeholder.
    """
    env_version = os.environ.get("APP_VERSION")
    if env_version and env_version != _UNKNOWN:
        return env_version.strip()

    version_file = _find_version_file()
    if version_file is None:
        logger.warning(
            "VERSION file not found in any ancestor of %s; app_version unavailable",
            Path(__file__).resolve(),
        )
        return _UNKNOWN

    try:
        content = version_file.read_text(encoding="utf-8").strip()
        if content:
            return content
        logger.warning("VERSION file at %s is empty; app_version unavailable", version_file)
    except FileNotFoundError:
        logger.warning("VERSION file not found at %s; app_version unavailable", version_file)
    except OSError as exc:  # unreadable file, permission error, etc.
        logger.warning("Could not read VERSION file at %s: %s", version_file, exc)

    return _UNKNOWN


def get_app_version() -> str:
    """Public entry point for the human-facing application version (ADR-017).

    Thin wrapper over :func:`_resolve_app_version` so non-view callers (the MCP
    ``serverInfo``/discovery payloads) depend on a stable public name rather
    than the private helper. Resolution order stays
    ``APP_VERSION`` env -> root ``VERSION`` file -> ``"unknown"`` — the single
    source ``GET /api/v1/version/`` already uses, so the server cannot
    advertise two different versions.
    """
    return _resolve_app_version()


class VersionView(APIView):
    """``GET /api/v1/version/`` — deployed build metadata.

    PUBLIC endpoint (``AllowAny``, no ``BearerTokenAuthentication``): used
    unauthenticated by the SPA's login page build indicator
    (``frontend/src/components/NavigationShell/LoginPage.tsx``), so it must
    stay reachable without a Bearer token/tenant context.

    #74: the full 40-char commit SHA and the exact build timestamp are
    deliberately NOT exposed here — they let an attacker pinpoint the exact
    vulnerable code revision (useful once a CVE is disclosed for this
    project) and correlate build/deploy timing. Only the truncated 7-char
    ``commit_short`` (matches the informal "Build <short-sha>" convention
    already used in the UI) and the human release version are public. The
    full commit SHA and build timestamp remain available to operators via
    server logs / the deployment pipeline, not this endpoint.
    """

    authentication_classes: list = []
    permission_classes = [AllowAny]

    @extend_schema(
        # The body is two fixed strings — small enough to state honestly
        # instead of publishing the permissive fallback.
        responses={
            200: inline_serializer(
                name="VersionResponse",
                fields={
                    "app_version": serializers.CharField(
                        help_text="Human release version (APP_VERSION or VERSION file)."
                    ),
                    "commit_short": serializers.CharField(
                        help_text="Truncated 7-character commit SHA, or 'unknown'."
                    ),
                },
            )
        },
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Return the app version and a truncated (7-char) commit SHA only."""
        commit = _resolve_commit_sha()
        commit_short = commit[:7] if commit != "unknown" else "unknown"
        return Response(
            {
                "app_version": _resolve_app_version(),
                "commit_short": commit_short,
            }
        )


__all__ = ["VersionView", "get_app_version"]
