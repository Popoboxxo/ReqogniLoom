"""Rate limiting for the MCP transport endpoints (SYSTEMAUDIT-2026-08-27 finding A).

The views in :mod:`mcp_server.views` are plain Django ``View`` classes, not DRF
views, so ``REST_FRAMEWORK["DEFAULT_THROTTLE_CLASSES"]`` never applied to
``/mcp/*``: every MCP endpoint accepted an unbounded request rate. That left
three doors open — unbounded SSE session creation (each handshake allocates a
Redis binding plus a streaming connection), unbounded tool dispatch (LLM-backed
tools cost real money per call), and an unbounded number of credential
presentations against the handshake.

Rather than introduce a *second* rate-limiting mechanism, this module reuses the
one the project already runs: DRF's ``SimpleRateThrottle`` counting through
Django's default cache, which is Redis-backed (``settings.CACHES``, db 1). The
counters are therefore shared across processes and workers, they honour the same
``"<count>/<period>"`` rate syntax, an empty env value disables them, and
``override_settings`` reconfigures them in tests — exactly like
:mod:`rest_api.throttling`. ``SimpleRateThrottle`` only reads ``request.META``,
so it works unchanged on a plain ``HttpRequest``.

Two counters, mirroring the split :mod:`rest_api.throttling` settled on for
#269:

* :class:`McpApiKeyRateThrottle` — the primary per-credential budget, keyed on a
  digest of the presented API key (or, on the message endpoint, of the SSE
  session id that stands in for it). One noisy client therefore cannot spend
  another client's budget.
* :class:`McpIpRateThrottle` — a deliberately much looser per-IP backstop that
  also covers requests carrying no credential at all, or a different one each
  time, which the per-credential counter cannot see.

  This is explicitly **not** sold as a brute-force defence: a ``reqlo_`` key is
  40 characters drawn from ``secrets.choice`` (``generate_api_key_plaintext``),
  so guessing one is infeasible at any rate a throttle could permit. Its job is
  to bound the *cost* of a flood. It is kept loose on purpose because DRF's
  ``NUM_PROXIES`` is unset project-wide and the bucket identity deliberately
  ignores the client-supplied ``X-Forwarded-For`` (see
  :meth:`McpIpRateThrottle.get_ident`): behind a reverse proxy every caller
  collapses into a single bucket, and a tight per-IP limit would then be a
  self-inflicted outage rather than a defence.

**Ordering contract (RES-02, findings 221 + N6).** The two counters are charged
in a strict, credential-aware order, and the transport views must respect it:

1. :func:`check_mcp_ip_rate_limit` runs first, *before* authentication. It keys
   only on the client IP, so it can never mint a bucket for a presented value —
   the unauthenticated flood is bounded without amplifying the cache.
2. Authentication validates the credential.
3. :func:`check_mcp_key_rate_limit` runs *after* authentication and only for
   the now-verified credential.

The pre-RES-02 code charged the per-credential bucket first, for *any* presented
value. Because ``McpApiKeyRateThrottle`` keys on a digest of that value, every
distinct — including every *invalid* — credential created its own
``throttle_mcp_key_<sha256[:32]>`` key: a 401 could fill Redis, and an attacker
could grow the keyspace without bound against ``maxmemory 256mb`` /
``noeviction``. Keeping the per-key charge behind authentication is what closes
that amplification; an unverified credential never reaches
:func:`check_mcp_key_rate_limit`.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse, JsonResponse

from mcp_server.protocol_handler import (
    ERROR_CODES,
    TRANSPORT_ERROR_CODE_MAP,
)
from rest_api.throttling import DynamicRateThrottle

__all__ = [
    "McpApiKeyRateThrottle",
    "McpIpRateThrottle",
    "api_key_from_request",
    "check_mcp_ip_rate_limit",
    "check_mcp_key_rate_limit",
    "rate_limited_jsonrpc_response",
    "rate_limited_plain_response",
    "service_unavailable_jsonrpc_response",
    "service_unavailable_plain_response",
]

#: Error code surfaced to the client on refusal. Defined in
#: :mod:`mcp_server.protocol_handler` so the message stays in the one map that
#: is the single source of truth for MCP error wording.
RATE_LIMITED = "RATE_LIMITED"

#: Single source of truth for the operator-misconfiguration wording, shared by
#: the JSON-RPC 503 (sync transports) and the plain 503 (SSE handshake).
SERVICE_UNAVAILABLE_MESSAGE = (
    "The MCP endpoint is misconfigured and cannot serve requests."
)


def api_key_from_request(request: HttpRequest) -> str:
    """Return the API key presented in the request headers, or ``""``.

    Header-only, matching every other key-resolution path on this transport: a
    query-string or body key would leak the long-lived ``reqlo_*`` secret into
    proxy/access logs (REQ-018 / SYSTEM_AUDIT P-05).
    """
    auth = request.META.get("HTTP_AUTHORIZATION", "")
    if auth.startswith("Bearer "):
        return auth[7:]
    return request.META.get("HTTP_X_API_KEY", "")


def _credential_digest(credential: str) -> str:
    """Stable, cache-key-safe digest of a caller credential.

    Hashed rather than embedded verbatim for the same reason
    ``rest_api.throttling._username_digest`` hashes the login name: the value is
    a secret (an API key, or a session id bound to one), it must stay inside the
    character and length limits of every cache backend, and a cache dump must
    not read like a credential list.
    """
    return hashlib.sha256(credential.encode("utf-8")).hexdigest()[:32]


class McpApiKeyRateThrottle(DynamicRateThrottle):
    """Per-credential cap for the MCP transport endpoints.

    The credential is passed in explicitly instead of being read off the
    request, because the three MCP endpoints identify a caller differently: the
    HTTP transport and the SSE handshake carry the API key in a header, while
    ``/mcp/messages/`` carries only a ``session_id`` whose server-side binding
    *is* the credential (REQ-018 / SYSTEM_AUDIT P-02). Both are secrets that
    identify one client, which is all this counter needs.

    **Contract (RES-02):** the credential must be *authenticated* before this
    counter is charged. Use :func:`check_mcp_key_rate_limit`, which never
    charges an empty value; do not instantiate this class directly on an
    unverified request value (see the module docstring on the amplification).
    """

    scope = "mcp_key"

    def __init__(self, credential: str = "") -> None:
        try:
            super().__init__()
        except ValueError as exc:
            raise ImproperlyConfigured(
                "Invalid MCP_RATE_LIMIT_KEY: expected '<count>/<period>' "
                f"(e.g. '240/min'), got {exc}."
            ) from exc
        self._credential = credential

    def get_cache_key(self, request: HttpRequest, view: Any = None) -> str | None:
        """Bucket key for this credential, or ``None`` when there is none.

        ``None`` means "not applicable" to ``SimpleRateThrottle`` — an
        anonymous request is then bounded by :class:`McpIpRateThrottle` alone.
        """
        if not self._credential:
            return None
        return self.cache_format % {
            "scope": self.scope,
            "ident": _credential_digest(self._credential),
        }


class McpIpRateThrottle(DynamicRateThrottle):
    """Looser per-IP backstop for the MCP transport endpoints.

    Applies to every request, credentialed or not — see the module docstring for
    why it is intentionally the weaker of the two counters.
    """

    scope = "mcp_ip"

    def get_ident(self, request: HttpRequest) -> str:
        """Unforgeable bucket identity: the transport peer, hashed (H-252).

        DRF's stock ``SimpleRateThrottle.get_ident`` folds the **client-supplied**
        ``X-Forwarded-For`` into the key whenever ``NUM_PROXIES`` is unset (this
        project's default), so a caller could rotate that header per request and
        mint a fresh bucket each time: the documented per-IP backstop would not
        exist, while the key space grew with attacker input.

        This delegates to :func:`auth_tenancy.admin_lockout.resolve_client_ip` —
        the same anti-spoofing resolver the admin lockout and the memory webhook
        throttle use, which keys on ``REMOTE_ADDR`` and only consults
        ``X-Forwarded-For`` when the operator has explicitly declared a proxy
        depth. The result is a normalised IP literal, SHA-256-truncated so the
        cache key length is constant and cannot be steered by a header.
        """
        from auth_tenancy.admin_lockout import resolve_client_ip

        return hashlib.sha256(resolve_client_ip(request).encode("utf-8")).hexdigest()[:32]

    def get_cache_key(self, request: HttpRequest, view: Any = None) -> str | None:
        return self.cache_format % {
            "scope": self.scope,
            "ident": self.get_ident(request),
        }


def _charge_or_refuse(throttle: DynamicRateThrottle, request: HttpRequest) -> float | None:
    """Charge *throttle* for this request; return retry-after on refusal, else None.

    ``SimpleRateThrottle.wait()`` returns ``None`` once the recorded history has
    overshot the bucket, which is treated as "wait the minimum" rather than
    omitting the hint entirely (a client must never read ``Retry-After: 0`` as
    "retry immediately"). Both helpers below share this so the floor lives in
    exactly one place.
    """
    if not throttle.allow_request(request, None):
        # SEC-07: a fail-closed refusal (cache down) happens before DRF records
        # `history`, so `wait()` would raise AttributeError. Treat a missing
        # history as "retry after the minimum" instead of crashing.
        try:
            wait = throttle.wait()
        except Exception:  # noqa: BLE001 — no history recorded on a fail-closed refusal
            wait = None
        return max(float(wait or 1.0), 1.0)
    return None


def check_mcp_ip_rate_limit(request: HttpRequest) -> float | None:
    """Charge the per-IP backstop; return retry-after on refusal.

    Safe to run **before** authentication: the bucket is keyed on the client IP
    alone, so no presented credential can create a cache key here. This is the
    only throttle the transport views charge before authenticating, and the
    reason an unauthenticated flood is still bounded without amplifying the
    Redis keyspace (RES-02 / findings 221, N6).
    """
    return _charge_or_refuse(McpIpRateThrottle(), request)


def check_mcp_key_rate_limit(request: HttpRequest, credential: str) -> float | None:
    """Charge the per-credential budget for an **already-authenticated** credential.

    The caller must have verified *credential* first. Charging an unverified
    value is exactly the RES-02 amplification defect: :class:`McpApiKeyRateThrottle`
    keys on a digest of whatever it is given, so every distinct value —
    including every invalid API key an attacker presents — would mint its own
    ``throttle_mcp_key_<sha256[:32]>`` cache key. A spray of random keys then
    grows Redis without bound against the configured Redis ``maxmemory`` /
    ``noeviction``, and
    a 401 fills buckets before any authentication happens.

    An empty credential returns ``None`` immediately and touches no cache:
    anonymous requests are bounded by :func:`check_mcp_ip_rate_limit` alone,
    which is why the pre-RES-02 combined helper is gone rather than merely
    reordered.
    """
    if not credential:
        return None
    return _charge_or_refuse(McpApiKeyRateThrottle(credential), request)


def _retry_after_seconds(retry_after: float) -> int:
    """Whole seconds for the ``Retry-After`` header (RFC 9110 §10.2.3)."""
    return max(int(math.ceil(retry_after)), 1)


def rate_limited_jsonrpc_response(
    retry_after: float, *, request_id: Any = None
) -> HttpResponse:
    """429 in the transport-level JSON-RPC error envelope.

    Uses the string ``error_code`` shape (REQ-047) that the other transport-level
    rejections in :mod:`mcp_server.views` emit — ``McpMessagesView._error_response``
    and ``McpHttpTransportView``'s INTERNAL_ERROR body — rather than the numeric
    ``code`` shape ``ErrorFormatter`` produces for handler-level errors. This
    rejection happens before any handler runs, so it belongs to the former group.
    """
    seconds = _retry_after_seconds(retry_after)
    body = {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {
            "code": TRANSPORT_ERROR_CODE_MAP[RATE_LIMITED],
            "error_code": RATE_LIMITED,
            "message": ERROR_CODES[RATE_LIMITED],
            "data": {"retry_after_seconds": seconds, "retryable": True},
        },
    }
    response = HttpResponse(
        json.dumps(body),
        content_type="application/json",
        status=429,
    )
    response["Retry-After"] = str(seconds)
    return response


def service_unavailable_jsonrpc_response(
    *, request_id: Any = None, retry_after: int = 60
) -> HttpResponse:
    """503 in the transport-level JSON-RPC envelope for a misconfigured server.

    A malformed ``MCP_RATE_LIMIT_KEY`` is an operator error, not a client
    error: the client can only retry later, and the operator gets the real
    cause from ``rest_api.E001`` at startup. The ``Retry-After`` header keeps
    the answer actionable for a client that respects it (#1738).
    """
    body = {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {
            "code": TRANSPORT_ERROR_CODE_MAP["SERVICE_UNAVAILABLE"],
            "error_code": "SERVICE_UNAVAILABLE",
            "message": SERVICE_UNAVAILABLE_MESSAGE,
            "data": {"retry_after_seconds": retry_after, "retryable": True},
        },
    }
    response = HttpResponse(
        json.dumps(body),
        content_type="application/json",
        status=503,
    )
    response["Retry-After"] = str(retry_after)
    return response


def rate_limited_plain_response(retry_after: float) -> JsonResponse:
    """429 in the SSE handshake's own ``{"error": "..."}`` error shape.

    ``GET /mcp/sse/`` is not a JSON-RPC call, and its existing 401/500 replies
    use this flat shape; answering a 429 in a third shape would only give
    clients one more thing to branch on.
    """
    seconds = _retry_after_seconds(retry_after)
    response = JsonResponse({"error": ERROR_CODES[RATE_LIMITED]}, status=429)
    response["Retry-After"] = str(seconds)
    return response


def service_unavailable_plain_response(retry_after: int = 60) -> JsonResponse:
    """503 in the SSE handshake's flat error shape for a misconfigured server.

    The synchronous transports answer a malformed throttle rate with the
    JSON-RPC 503 from :func:`service_unavailable_jsonrpc_response`. The SSE
    handshake is not a JSON-RPC call, so it gets the same status, the same
    ``Retry-After`` contract and the same message in its existing flat shape
    (API-007) — never an unhandled 500 from ``ImproperlyConfigured``.
    """
    response = JsonResponse({"error": SERVICE_UNAVAILABLE_MESSAGE}, status=503)
    response["Retry-After"] = str(retry_after)
    return response
