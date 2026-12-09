"""Regression tests for CORS enforcement (REQ-081, issue #2339).

``CORS_ALLOWED_ORIGINS``/``CORS_EXPOSE_HEADERS`` were configured but inert:
``django-cors-headers`` was not installed and its middleware was not in
``MIDDLEWARE``, so no REST response ever carried ``Access-Control-Allow-Origin``
and the SPA could only talk to the API through the same-origin proxy.

Load-bearing semantics pinned here:

* CorsMiddleware sits above authentication: a credential-less preflight is
  answered with 200 before DRF auth can turn it into a 401.
* Only allowlisted origins are reflected, and always with the exact Origin
  value (never ``*``, never a comma-joined duplicate), together with
  ``Access-Control-Allow-Credentials: true``.
* ``CORS_URLS_REGEX`` keeps /mcp/ and the deprecated /api/v1/mcp/ alias on the
  hand-rolled helper in ``mcp_server/views.py``: one writer per response.
* ``*`` and ``null`` are rejected at startup instead of silently widening the
  allowlist.
"""

from __future__ import annotations

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import Client, override_settings

from reqogniloom import settings as project_settings

ALLOWED_ORIGIN = "http://localhost:5173"
FOREIGN_ORIGIN = "https://evil.example.com"


# ---------------------------------------------------------------------------
# Simple requests: allowlisted, foreign and absent Origin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@override_settings(CORS_ALLOWED_ORIGINS=[ALLOWED_ORIGIN])
def test_allowed_origin_is_reflected_on_a_simple_request() -> None:
    response = Client().get("/api/v1/version/", HTTP_ORIGIN=ALLOWED_ORIGIN)

    assert response.status_code == 200
    assert response["Access-Control-Allow-Origin"] == ALLOWED_ORIGIN
    assert response["Access-Control-Allow-Credentials"] == "true"
    # Vary tokens are case-insensitive; django-cors-headers appends "origin".
    assert "origin" in response["Vary"].lower()
    exposed = response["Access-Control-Expose-Headers"]
    assert "Content-Disposition" in exposed
    assert "Retry-After" in exposed


@pytest.mark.django_db
@override_settings(CORS_ALLOWED_ORIGINS=[ALLOWED_ORIGIN])
def test_foreign_origin_gets_no_cors_headers() -> None:
    response = Client().get("/api/v1/version/", HTTP_ORIGIN=FOREIGN_ORIGIN)

    assert response.status_code == 200
    assert "Access-Control-Allow-Origin" not in response
    assert "Access-Control-Allow-Credentials" not in response


@pytest.mark.django_db
@override_settings(CORS_ALLOWED_ORIGINS=[ALLOWED_ORIGIN])
def test_request_without_origin_gets_no_cors_headers() -> None:
    response = Client().get("/api/v1/version/")

    assert response.status_code == 200
    assert "Access-Control-Allow-Origin" not in response


# ---------------------------------------------------------------------------
# Preflight
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_unauthenticated_requirement_list_is_rejected() -> None:
    """Baseline: the auth barrier the preflight must never reach."""
    response = Client().get("/api/v1/requirements/")

    assert response.status_code == 401


@override_settings(CORS_ALLOWED_ORIGINS=[ALLOWED_ORIGIN])
def test_preflight_is_answered_before_authentication() -> None:
    """OPTIONS without cookie/API key must be a 200 CORS answer, not a 401."""
    response = Client().options(
        "/api/v1/requirements/",
        HTTP_ORIGIN=ALLOWED_ORIGIN,
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET",
    )

    assert response.status_code == 200
    assert response["Access-Control-Allow-Origin"] == ALLOWED_ORIGIN
    assert response["Access-Control-Allow-Credentials"] == "true"
    assert "GET" in response["Access-Control-Allow-Methods"]
    allowed_headers = response["Access-Control-Allow-Headers"].lower()
    for expected in (
        "content-type",
        "authorization",
        "x-csrftoken",
        "x-api-key",
        "if-match",
        "idempotency-key",
    ):
        assert expected in allowed_headers, f"{expected} missing from {allowed_headers!r}"


@override_settings(CORS_ALLOWED_ORIGINS=[ALLOWED_ORIGIN])
def test_foreign_preflight_gets_no_cors_headers() -> None:
    response = Client().options(
        "/api/v1/version/",
        HTTP_ORIGIN=FOREIGN_ORIGIN,
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET",
    )

    assert response.status_code == 200
    assert "Access-Control-Allow-Origin" not in response


# ---------------------------------------------------------------------------
# /mcp/ keeps the hand-rolled helper (CORS_URLS_REGEX excludes it)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@override_settings(CORS_ALLOWED_ORIGINS=[ALLOWED_ORIGIN])
def test_mcp_sse_options_stay_on_the_hand_rolled_helper() -> None:
    # With Access-Control-Request-Method a CORS middleware would short-circuit
    # the OPTIONS request; the helper's answer below proves it did not.
    response = Client().options(
        "/mcp/sse/",
        HTTP_ORIGIN=ALLOWED_ORIGIN,
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET",
    )

    assert response.status_code == 200
    assert response["Access-Control-Allow-Origin"] == ALLOWED_ORIGIN
    exposed = response["Access-Control-Expose-Headers"]
    assert "ETag" in exposed
    assert "Mcp-Session-Id" in exposed
    # The helper's exact method list, not django-cors-headers' default
    # ("DELETE, GET, OPTIONS, PATCH, POST, PUT"): the middleware must not
    # process /mcp/ at all.
    assert response["Access-Control-Allow-Methods"] == "GET, OPTIONS"
    assert "Access-Control-Max-Age" not in response


@pytest.mark.django_db
@override_settings(CORS_ALLOWED_ORIGINS=[ALLOWED_ORIGIN])
def test_deprecated_mcp_alias_preflight_has_a_single_origin_writer() -> None:
    response = Client().options(
        "/api/v1/mcp/sse/",
        HTTP_ORIGIN=ALLOWED_ORIGIN,
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET",
    )

    assert response.status_code == 200
    assert response["Access-Control-Allow-Methods"] == "GET, OPTIONS"
    assert "Mcp-Session-Id" in response["Access-Control-Expose-Headers"]
    # Exactly the Origin: a second writer would overwrite (not append) the
    # value, and any comma-joined or duplicated value would be a bug.
    assert response["Access-Control-Allow-Origin"] == ALLOWED_ORIGIN


@pytest.mark.django_db
@override_settings(CORS_ALLOWED_ORIGINS=[ALLOWED_ORIGIN])
def test_deprecated_mcp_alias_plain_options_keeps_helper_headers() -> None:
    response = Client().options("/api/v1/mcp/sse/", HTTP_ORIGIN=ALLOWED_ORIGIN)

    assert response.status_code == 200
    assert response["Access-Control-Allow-Methods"] == "GET, OPTIONS"
    allowed_headers = response["Access-Control-Allow-Headers"]
    assert "X-API-Key" in allowed_headers
    assert "Mcp-Session-Id" in allowed_headers


# ---------------------------------------------------------------------------
# Settings: fail-closed configuration
# ---------------------------------------------------------------------------


@override_settings(CORS_ALLOWED_ORIGINS=[ALLOWED_ORIGIN])
def test_wildcards_are_rejected_by_the_settings_validation() -> None:
    assert settings.CORS_ALLOW_ALL_ORIGINS is False
    for origins in (["null"], ["*"], ["https://ok.example.com", "null"]):
        with pytest.raises(ImproperlyConfigured):
            project_settings._validate_cors_origins(origins)


@override_settings(CORS_ALLOWED_ORIGINS=[ALLOWED_ORIGIN])
def test_a_normal_origin_passes_the_settings_validation() -> None:
    origins = ["https://app.example.com", "http://localhost:5173"]
    assert project_settings._validate_cors_origins(origins) == origins


@override_settings(CORS_ALLOWED_ORIGINS=[ALLOWED_ORIGIN])
def test_origins_are_stripped_and_paths_rejected() -> None:
    # A stray space would be trimmed, not carried into the comparison.
    assert project_settings._validate_cors_origins([" http://localhost:5173 "]) == [
        "http://localhost:5173"
    ]
    # A browser Origin never carries a path or a trailing slash: such an entry
    # would never match and is refused instead of being silently inert.
    for origins in (
        ["http://localhost:5173/"],
        ["https://app.example.com/some/path"],
    ):
        with pytest.raises(ImproperlyConfigured):
            project_settings._validate_cors_origins(origins)


@override_settings(CORS_ALLOWED_ORIGINS=[ALLOWED_ORIGIN])
def test_middleware_and_app_are_wired() -> None:
    assert "corsheaders" in settings.INSTALLED_APPS
    assert "corsheaders.middleware.CorsMiddleware" in settings.MIDDLEWARE
    # Above authentication is the point: a preflight must never reach it.
    middleware = list(settings.MIDDLEWARE)
    assert middleware.index("corsheaders.middleware.CorsMiddleware") < middleware.index(
        "django.contrib.auth.middleware.AuthenticationMiddleware"
    )
