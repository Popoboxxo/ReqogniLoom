"""#2359 - overload responses carry Retry-After, X-Request-ID and the envelope.

uvicorn answers a request over ``limit_concurrency`` itself (the Django app is
never invoked), so the only seam is the ``service_unavailable`` symbol. These
tests pin the replacement response and the patch that installs it.
"""
from __future__ import annotations

import asyncio
import json
import uuid

from reqogniloom import overload


class _Recorder:
    """Collect the ASGI messages a response app sends."""

    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def __call__(self, message: dict) -> None:
        self.messages.append(message)


def _run(headers: list[tuple[bytes, bytes]] | None = None) -> tuple[dict, dict]:
    send = _Recorder()
    scope = {"type": "http", "method": "GET", "headers": headers or []}
    asyncio.run(overload.service_unavailable(scope, None, send))
    start, body = send.messages
    return start, body


def _headers(start: dict) -> dict[bytes, bytes]:
    return dict(start["headers"])


class TestOverloadResponse:
    def test_status_and_retry_hint(self) -> None:
        start, _ = _run()

        headers = _headers(start)
        assert start["status"] == 503
        assert headers[b"retry-after"] == b"1"
        assert headers[b"content-type"] == b"application/json"
        assert headers[b"cache-control"] == b"no-store"
        assert headers[b"connection"] == b"close"

    def test_body_is_the_canonical_envelope(self) -> None:
        start, body = _run()

        payload = json.loads(body["body"])
        assert set(payload["error"]) == {"code", "message", "details", "request_id"}
        assert payload["error"]["code"] == "SERVICE_UNAVAILABLE"
        assert body["more_body"] is False

    def test_content_length_matches_the_body(self) -> None:
        start, body = _run()

        assert int(_headers(start)[b"content-length"]) == len(body["body"])

    def test_request_id_is_echoed_in_header_and_body(self) -> None:
        start, body = _run()

        request_id = _headers(start)[b"x-request-id"].decode("ascii")
        uuid.UUID(request_id)  # must be a well-formed UUID
        assert json.loads(body["body"])["error"]["request_id"] == request_id

    def test_valid_incoming_request_id_is_mirrored(self) -> None:
        incoming = str(uuid.uuid4())

        start, body = _run([(b"x-request-id", incoming.encode("ascii"))])

        assert _headers(start)[b"x-request-id"] == incoming.encode("ascii")
        assert json.loads(body["body"])["error"]["request_id"] == incoming

    def test_invalid_incoming_request_id_is_replaced(self) -> None:
        start, body = _run([(b"x-request-id", b"not-a-uuid")])

        request_id = _headers(start)[b"x-request-id"].decode("ascii")
        assert request_id != "not-a-uuid"
        uuid.UUID(request_id)
        assert json.loads(body["body"])["error"]["request_id"] == request_id


class TestInstall:
    def test_patches_flow_control_and_already_imported_protocols(self) -> None:
        import uvicorn.protocols.http.h11_impl as h11_impl
        from uvicorn.protocols.http import flow_control

        overload.install_overload_response()

        assert flow_control.service_unavailable is overload.service_unavailable
        assert h11_impl.service_unavailable is overload.service_unavailable

    def test_is_idempotent(self) -> None:
        from uvicorn.protocols.http import flow_control

        overload.install_overload_response()
        overload.install_overload_response()

        assert flow_control.service_unavailable is overload.service_unavailable

    def test_asgi_entry_point_installs_it(self) -> None:
        from uvicorn.protocols.http import flow_control

        import reqogniloom.asgi  # noqa: F401  (import installs the response)

        assert flow_control.service_unavailable is overload.service_unavailable
