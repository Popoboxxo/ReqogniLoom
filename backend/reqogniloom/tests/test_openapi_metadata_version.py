"""Regression tests for the OpenAPI ``info.version`` metadata (AUD-031).

``SPECTACULAR_SETTINGS["VERSION"]`` used to be the literal ``"0.1.0"``, which
contradicted both the ``/api/v1/`` routing and the product version: SDK
generators stamped the schema as v0.1.0 while the paths said v1. The static
value is only a fallback -- ``rest_api.openapi.enforce_common_error_responses``
overwrites ``info.version`` with the running application version on every
generated document -- so it must stay a non-lying API-major marker (``v1``)
and must never hard-code a product version.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings

from reqogniloom.version import get_app_version
from rest_api.openapi import enforce_common_error_responses


def test_spectacular_settings_version_is_api_major_fallback() -> None:
    """The static fallback names the API major, not a stale product version."""
    version = settings.SPECTACULAR_SETTINGS["VERSION"]
    assert version == "v1"
    assert version != "0.1.0"


def test_postprocessing_hook_publishes_running_app_version() -> None:
    """The hook keeps overriding the fallback with the live app version."""
    document: dict[str, Any] = {"info": {"version": "v1"}, "paths": {}}

    result = enforce_common_error_responses(document, None, None, False)

    assert result["info"]["version"] == get_app_version()
