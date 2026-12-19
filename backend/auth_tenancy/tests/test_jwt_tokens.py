"""Hardening tests for :mod:`auth_tenancy.jwt_tokens` (#2518 H-13).

``decode_jwt`` is the authentication boundary: every malformed input must
surface as :class:`~auth_tenancy.errors.AuthenticationFailed` (a 401), never as
the underlying ``AttributeError``/``ValueError``/``TypeError`` which the DRF
boundary would answer with a 500. The previous implementation only caught
``ValueError``/``JSONDecodeError`` around the base64/JSON parsing, so a token
whose header or payload decoded to a non-object JSON value (``null``, a list, a
string) reached ``.get`` and raised ``AttributeError``; a non-numeric ``exp``
or ``nbf`` raised ``ValueError``/``TypeError`` from ``int()``.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

import pytest

from auth_tenancy.errors import AuthenticationFailed
from auth_tenancy.jwt_tokens import decode_jwt, encode_hs256

_SECRET = "jwt-hardening-secret"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _sign(header: object, payload: object, secret: str = _SECRET) -> str:
    """Mint a correctly signed token from arbitrary JSON values."""
    header_b64 = _b64url(json.dumps(header).encode())
    payload_b64 = _b64url(json.dumps(payload).encode())
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    signature = hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()
    return f"{header_b64}.{payload_b64}.{_b64url(signature)}"


def _future_exp() -> int:
    return int(time.time()) + 60


@pytest.mark.parametrize(
    ("header", "payload"),
    [
        ([1, 2], {"exp": _future_exp()}),
        (None, {"exp": _future_exp()}),
        ("HS256", {"exp": _future_exp()}),
        ({"alg": "HS256"}, [1, 2]),
        ({"alg": "HS256"}, None),
        ({"alg": "HS256"}, "claims"),
        ({"alg": "HS256"}, 42),
    ],
)
def test_non_object_header_or_payload_is_invalid_token(
    header: object, payload: object
) -> None:
    """JSON allows any top-level value; only objects can carry JWT claims."""
    with pytest.raises(AuthenticationFailed) as excinfo:
        decode_jwt(_sign(header, payload), secret=_SECRET)
    assert excinfo.value.code == "invalid_token"


@pytest.mark.parametrize("value", ["not-a-number", {"nested": 1}, [1], "12.5"])
def test_non_numeric_exp_is_invalid_token(value: object) -> None:
    with pytest.raises(AuthenticationFailed) as excinfo:
        decode_jwt(_sign({"alg": "HS256"}, {"exp": value}), secret=_SECRET)
    assert excinfo.value.code == "invalid_token"


@pytest.mark.parametrize("value", ["not-a-number", {"nested": 1}, [1]])
def test_non_numeric_nbf_is_invalid_token(value: object) -> None:
    payload = {"exp": _future_exp(), "nbf": value}
    with pytest.raises(AuthenticationFailed) as excinfo:
        decode_jwt(_sign({"alg": "HS256"}, payload), secret=_SECRET)
    assert excinfo.value.code == "invalid_token"


def test_non_string_token_is_invalid_token() -> None:
    """A non-string token must not escape as ``AttributeError`` from ``split``."""
    for token in (None, 42, b"a.b.c"):
        with pytest.raises(AuthenticationFailed) as excinfo:
            decode_jwt(token, secret=_SECRET)  # type: ignore[arg-type]
        assert excinfo.value.code == "invalid_token"


def test_valid_token_still_decodes() -> None:
    exp = _future_exp()
    token = encode_hs256({"exp": exp, "sub": "u1"}, _SECRET)
    assert decode_jwt(token, secret=_SECRET) == {"exp": exp, "sub": "u1"}
