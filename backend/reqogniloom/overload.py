"""Canonical overload response for uvicorn's connection-level 503 (#2359).

The problem
-----------
``BoundedUvicornWorker`` maps the ASGI thread budget onto uvicorn's
``limit_concurrency`` (see :mod:`reqogniloom.worker`). Once the ceiling is
reached, uvicorn's HTTP protocol answers the next request *itself*, before the
Django application is ever invoked::

    # uvicorn/protocols/http/h11_impl.py (handle_events, h11.Request branch)
    if len(self.connections) >= self.limit_concurrency or len(self.tasks) >= self.limit_concurrency:
        app = service_unavailable

``service_unavailable`` lives in ``uvicorn/protocols/http/flow_control.py`` and
today returns a bare ``503 Service Unavailable`` as ``text/plain``, without a
``Retry-After`` header, without the project's error envelope and without an
``X-Request-ID``. A client therefore cannot tell overload from an outage, and
support cannot correlate a report with a log line.

Why a middleware cannot fix this
-------------------------------
Because uvicorn substitutes the *whole app* for that request, an ASGI
middleware inside ``reqogniloom.asgi:application`` never runs for it. The only
seam is the ``service_unavailable`` symbol the protocol modules import at
module load time, which this module replaces with the canonical response
below.

The fix
-------
:func:`install_overload_response` patches ``flow_control.service_unavailable``
and - when a protocol module was already imported (the ``uvicorn`` dev entry
point imports it before the app, gunicorn after) - the module-level binding in
``h11_impl``/``httptools_impl``. It is idempotent and is called from
``reqogniloom.asgi``, the one entry point both deployments share.

The response keeps the 503 status (the request was not rate limited, the server
is temporarily at capacity; RFC 9110 §15.6.4) but carries:

* ``Retry-After: 1`` - a slot usually frees within a request,
* ``X-Request-ID`` - validated from the incoming header or freshly generated,
  mirrored in the body's ``error.request_id``,
* the project's ``SERVICE_UNAVAILABLE`` envelope (``application/json``),
* ``Cache-Control: no-store`` and ``Connection: close``.

This depends on uvicorn's internal symbol, so ``uvicorn`` is pinned below 1.0
(``backend/requirements.txt``) and
``reqogniloom/tests/test_overload_response_2359.py`` fails loudly if the
seam moves.
"""
from __future__ import annotations

import json
import sys
import uuid
from typing import Any

#: Seconds a client should wait before retrying an overloaded request.
RETRY_AFTER_SECONDS = 1

#: uvicorn protocol modules that bind ``service_unavailable`` at import time.
_PROTOCOL_MODULES = (
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.http.httptools_impl",
)


def _request_id(scope: dict[str, Any]) -> str:
    """Return the validated incoming ``X-Request-ID`` or a fresh UUID.

    Mirrors ``reqogniloom.middleware.RequestIdMiddleware``: a client-supplied
    value is only reused when it is a UUID, so garbage never reaches the
    header or the log correlation.
    """
    for name, value in scope.get("headers") or ():
        if name.lower() != b"x-request-id":
            continue
        raw = value.decode("latin-1").strip()
        try:
            uuid.UUID(raw)
        except (ValueError, TypeError, AttributeError):
            break
        return raw
    return str(uuid.uuid4())


def _payload(request_id: str) -> dict[str, Any]:
    """Build the canonical ``SERVICE_UNAVAILABLE`` envelope.

    The import is lazy (the same pattern ``DatabaseUnavailableMiddleware``
    uses) so this module stays importable without the DRF app: the overload
    path only pays for it when it actually runs.
    """
    from rest_api.serializers_common import build_error_response

    payload = build_error_response("SERVICE_UNAVAILABLE", lang="en")
    payload["error"]["request_id"] = request_id
    return payload


async def service_unavailable(scope: dict[str, Any], receive: Any, send: Any) -> None:
    """ASGI app answering an overloaded request with the canonical 503.

    Deliberately named like the uvicorn symbol it replaces; the signature is
    uvicorn's ``(scope, receive, send)``. ``receive`` is unused - the request is
    answered immediately and the connection is closed.
    """
    request_id = _request_id(scope)
    body = json.dumps(_payload(request_id)).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 503,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"retry-after", str(RETRY_AFTER_SECONDS).encode("ascii")),
                (b"x-request-id", request_id.encode("ascii")),
                (b"cache-control", b"no-store"),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body, "more_body": False})


def install_overload_response() -> None:
    """Patch uvicorn's overload response (idempotent).

    Called from ``reqogniloom.asgi`` - the shared entry point of the gunicorn
    worker and the dev ``uvicorn`` server - because import order differs
    between them: gunicorn imports the app before the protocol modules, the
    ``uvicorn`` CLI the other way round. Patching the already-imported modules
    via ``sys.modules`` covers both without forcing ``httptools`` to be
    imported.
    """
    from uvicorn.protocols.http import flow_control

    flow_control.service_unavailable = service_unavailable
    for module_name in _PROTOCOL_MODULES:
        module = sys.modules.get(module_name)
        if module is not None:
            module.service_unavailable = service_unavailable


__all__ = ["RETRY_AFTER_SECONDS", "install_overload_response", "service_unavailable"]
