"""#2358: ``/openapi.json`` is rendered once per process, then served cheaply.

The document (466 paths / 560 schemas, ~4.4 MB) used to be regenerated and
re-rendered on EVERY request (~3 s), served uncompressed and without any
validator, so each client re-downloaded 4.4 MB and every request occupied a
worker for seconds. These tests pin the fix at its observable seams:

* one render per process (a second GET does not call ``_render_document``),
* a stable ``ETag`` and ``304`` on a matching ``If-None-Match``,
* gzip on request (and only then), with the compressed document < 400 kB,
* ``HEAD`` answering like ``GET``,
* ``info.version`` still being the running application version,
* a new app version invalidating the cache (no TTL, no stale document).
"""
from __future__ import annotations

import gzip
import json

import pytest
from rest_framework.test import APIClient

from reqogniloom.version import get_app_version
from rest_api import openapi

pytestmark = pytest.mark.django_db

JSON_URLS = ["/openapi.json", "/api/openapi.json"]


@pytest.fixture(autouse=True)
def _clear_document_cache():
    """The cache is process-global by design; every test starts cold."""
    openapi._CACHE.clear()
    yield
    openapi._CACHE.clear()


def test_document_is_rendered_once_per_process(monkeypatch) -> None:
    """The second GET must be a cache hit, not another 3-second render."""
    original = openapi.CachedOpenApiJsonView._render_document
    calls: list[object] = []

    def counting_render(self, request):
        calls.append(request)
        return original(self, request)

    monkeypatch.setattr(
        openapi.CachedOpenApiJsonView, "_render_document", counting_render
    )

    client = APIClient()
    first = client.get("/openapi.json")
    second = client.get("/openapi.json")

    assert first.status_code == 200, first.content[:200]
    assert second.status_code == 200, second.content[:200]
    # Exact same bytes from memory, and exactly one render for both requests.
    assert first.content == second.content
    assert len(calls) == 1


@pytest.mark.parametrize("url", JSON_URLS)
def test_etag_is_stable_and_if_none_match_answers_304(url: str) -> None:
    client = APIClient()

    first = client.get(url)
    assert first.status_code == 200, first.content[:200]
    etag = first["ETag"]
    assert etag, "response must carry an ETag"
    assert first["Cache-Control"] == openapi.OPENAPI_CACHE_CONTROL

    again = client.get(url)
    assert again["ETag"] == etag

    not_modified = client.get(url, HTTP_IF_NONE_MATCH=etag)
    assert not_modified.status_code == 304
    assert not_modified["ETag"] == etag
    assert not_modified.content == b""


def test_gzip_when_requested_and_under_400_kb() -> None:
    client = APIClient()

    plain = client.get("/openapi.json")
    assert "Content-Encoding" not in plain

    compressed = client.get("/openapi.json", HTTP_ACCEPT_ENCODING="gzip")
    assert compressed["Content-Encoding"] == "gzip"
    assert "Accept-Encoding" in compressed["Vary"]
    # The acceptance criterion of #2358: < 400 kB on the wire.
    assert len(compressed.content) < 400_000, len(compressed.content)
    assert gzip.decompress(compressed.content) == plain.content

    # A gzip representation keeps a conditional GET working (weak compare).
    not_modified = client.get(
        "/openapi.json",
        HTTP_ACCEPT_ENCODING="gzip",
        HTTP_IF_NONE_MATCH=compressed["ETag"],
    )
    assert not_modified.status_code == 304


def test_gzip_is_not_forced_when_the_client_refuses_it() -> None:
    """``gzip;q=0`` is an explicit refusal, not an offer (RFC 9110 §12.5.3)."""
    response = APIClient().get("/openapi.json", HTTP_ACCEPT_ENCODING="gzip;q=0")

    assert response.status_code == 200
    assert "Content-Encoding" not in response


def test_head_answers_like_get() -> None:
    """HEAD carries GET's headers; the WSGI server drops the body."""
    client = APIClient()

    get_response = client.get("/openapi.json")
    head_response = client.head("/openapi.json")

    assert head_response.status_code == 200
    assert head_response["ETag"] == get_response["ETag"]
    assert head_response["Content-Type"] == get_response["Content-Type"]


def test_info_version_is_the_running_app_version() -> None:
    """Caching must not freeze a stale ``info.version`` into the document."""
    document = json.loads(APIClient().get("/openapi.json").content)

    assert document["info"]["version"] == get_app_version()


def test_a_new_app_version_invalidates_the_cache(monkeypatch) -> None:
    """Invalidation is by version, not by TTL: a new version re-renders."""
    client = APIClient()
    before = client.get("/openapi.json")
    assert before.status_code == 200

    monkeypatch.setenv("APP_VERSION", "9.9.9-test")
    after = client.get("/openapi.json")

    assert after.status_code == 200
    assert after["ETag"] != before["ETag"]
    assert json.loads(after.content)["info"]["version"] == "9.9.9-test"
