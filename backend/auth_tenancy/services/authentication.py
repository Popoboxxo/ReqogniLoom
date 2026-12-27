"""
COMP-AT-001 AuthenticationService — the single entry point for identity validation.

Responsibilities (REQ-L2-AT-001/002/009, REQ-L3-AT001-001/002/003):
- Validate JWT Bearer tokens (signature, exp, iss, aud) -> IdentityClaims.
- Validate API keys against the stored SHA-256 hash using ``hmac.compare_digest``
  (constant-time) -> IdentityClaims.
- API-key lifecycle: create (plaintext once), list (metadata only), revoke
  (effective immediately).

Output contract: :class:`~auth_tenancy.context.IdentityClaims` on IF-AT-INT-001
(to AuthorizationService) and IF-AT-INT-002 (to TenantContextService).

Architecture: docs/se/L1/Gesamtsystem/L2/AuthAndTenancySystem/
  Components/COMP-AT-001_AuthenticationService/
  L3_COMP-AT-001_AuthenticationService_Architecture.md
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, NamedTuple
from uuid import UUID

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone as django_timezone

from ..context import AuthMethod, IdentityClaims
from ..errors import AuthenticationFailed
from ..jwt_tokens import decode_jwt
from ..models import (
    API_KEY_SCOPE_AUTHOR,
    PRINCIPAL_TYPE_AGENT,
    PRINCIPAL_TYPE_USER,
    ApiKey,
    normalize_api_key_scope,
)
from ..models import MAX_ACTIVE_API_KEYS_PER_USER as _DEFAULT_MAX_ACTIVE_API_KEYS_PER_USER
from .refresh_token_store import (
    RefreshTokenState,
    claim_refresh_token,
    revoke_refresh_family,
    spend_refresh_token,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:  # pragma: no cover - import-time only, avoids a hard app dep
    from persistence.models import User

# API-key plaintext format: "reqlo_" + 40 url-safe-ish chars (REQ-L3-AT001-003).
_API_KEY_PREFIX = "reqlo_"
_API_KEY_RANDOM_LEN = 40
_API_KEY_ALPHABET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


@dataclass(frozen=True)
class ApiKeyCreationResult:
    """Result of creating an API key (REQ-L3-AT001-003).

    ``plaintext`` is present exactly once, here, and must be surfaced to the
    caller and then discarded. It is never persisted (only its hash is).
    """

    api_key_id: UUID
    name: str
    plaintext: str
    #: Capability tier the key was issued with (spec #865).
    scope: str = "write"
    #: MCP manifest curation prefixes (spec 6.2); empty = every group.
    tool_groups: tuple[str, ...] = ()


class ApiKeyLookupRow(NamedTuple):
    """One ``public.auth_api_key_lookup`` row (issue #1136, IC-1a-caller).

    The pre-auth credential lookup runs *before* any tenant context exists, so
    it can no longer go through the ORM (``ApiKey.unscoped``) once the table
    carries an RLS policy. It is served instead by a ``SECURITY DEFINER``
    function owned by the table owner, which the app role may ``EXECUTE``.
    This is the explicit, typed result contract of that function — the columns
    are named deterministically at the call site (no ``SELECT *``).

    ``expires_at`` is a raw column here, not the model property
    ``ApiKey.is_expired``: the caller computes expiry in Python so the exact
    same comparison (``<= now``) and status handling as before apply.
    """

    id: UUID
    user_id: UUID
    key_hash: str
    revoked_at: datetime | None
    expires_at: datetime | None
    principal_type: str
    scope: str | None
    workspace_ids: list
    agent_label: str
    tenant_id: UUID | None
    user_is_active: bool


#: Agent-key lifecycle rule messages (REQ-L3-AT001-003). Public so the REST
#: request serializer (``rest_api.api_key_serializers``) reports the very same
#: text the service raises — one rule, one wording, whichever layer answers
#: first (#1439).
AGENT_SCOPE_REQUIRED_MESSAGE = "Agent API keys require an explicit valid scope."
#: A non-empty fence must be canonical. An EMPTY fence is valid and means
#: "global" (every workspace of the tenant), so this is an invalid-value
#: message, not a required-field one.
AGENT_WORKSPACE_FENCE_INVALID_MESSAGE = (
    "Agent API keys require canonical workspace UUIDs when workspace_ids is set."
)
AGENT_EXPIRY_REQUIRED_MESSAGE = (
    "Agent API keys require a strictly future timezone-aware expires_at."
)

#: STAFF-account expiry rule under ``MFA_STAFF_ENFORCEMENT=required``
#: (WP E3.6, provisional ENT-E8 = A). A staff key created from a second-factor
#: session still outlives that session; requiring a hard expiry bounds how long
#: a key minted before a device loss or a role change can be used. Binding to
#: ``required`` (not ``optional``) because the current UI does not send
#: ``expires_at`` yet — WP E3.8 adds the field before the cutover.
STAFF_EXPIRY_REQUIRED_MESSAGE = (
    "Staff API keys require a strictly future timezone-aware expires_at while "
    "MFA_STAFF_ENFORCEMENT=required."
)


class ApiKeyPolicyError(ValueError):
    """A key-creation policy rejection that names the offending field.

    A plain ``ValueError`` cannot tell the REST layer *where* the problem is, so
    the 400 envelope carried no ``details`` entry and a client could not point
    at the field. :attr:`field` is the request field name (empty when the
    rejection is not field-specific), which ``ApiKeyViewSet.create`` turns into
    the project-wide ``{"field", "errors"}`` detail shape.
    """

    def __init__(self, message: str, *, field: str = "") -> None:
        self.field = field
        super().__init__(message)


class ApiKeyLimitError(ValueError):
    """The per-user active-key limit is reached (#2463).

    Carries the active keys that occupy the limit so the REST 400 can list
    them (id/name/timestamps) and the caller knows which one to revoke --
    a bare message left automation with no way out.
    """

    def __init__(self, message: str, *, active_keys: list[dict[str, object]]) -> None:
        self.active_keys = active_keys
        super().__init__(message)


def canonical_workspace_ids(workspace_ids: object) -> list[str] | None:
    """Return the canonical UUID strings of an agent workspace fence.

    ``None`` means the fence is unusable: empty, not a list/tuple, or containing
    an element that is not a UUID. This is the *single* implementation of the
    "canonical workspace UUID" rule: :meth:`AuthenticationService.create_api_key`
    and the REST request serializer both call it, so the two layers cannot drift
    apart (#1439).
    """
    if not isinstance(workspace_ids, (list, tuple)) or not workspace_ids:
        return None
    try:
        return [str(UUID(str(workspace_id))) for workspace_id in workspace_ids]
    except (ValueError, TypeError, AttributeError):
        return None


def is_future_timezone_aware(expires_at: object) -> bool:
    """True iff *expires_at* is a strictly future, timezone-aware datetime."""
    return (
        isinstance(expires_at, datetime)
        and expires_at.tzinfo is not None
        and expires_at.utcoffset() is not None
        and expires_at > datetime.now(UTC)
    )


def _api_key_pepper() -> str:
    """Return the configured server-side pepper, or ``""`` when unset."""
    return (getattr(settings, "API_KEY_PEPPER", "") or "").strip()


def _coerce_workspace_ids(value: object) -> object:
    """Decode a JSONB ``workspace_ids`` value read through a raw cursor.

    Django parses ``JSONField`` values in the ORM layer (``from_db_value``); a
    raw ``cursor.execute`` returns jsonb as its text representation. The
    ``validate_api_key`` contract expects a list, so decode here — a malformed
    value is returned unchanged and then rejected by the agent predicate.
    """
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return value
    return value


def _reuse_grace_seconds() -> float:
    """Return the refresh-token replay grace window in seconds (SA-32).

    ``0`` (the default) means strict reuse detection. Read per call rather than
    cached at import so ``override_settings`` works in tests and an operator can
    change it without a code change.
    """
    try:
        return float(getattr(settings, "AUTH_REFRESH_REUSE_GRACE_SECONDS", 0) or 0)
    except (TypeError, ValueError):  # pragma: no cover - misconfiguration
        return 0.0


def hash_api_key(plaintext: str) -> str:
    """Return the canonical stored hash for ``plaintext`` (REQ-L3-AT001-002).

    Two formats exist, distinguished by their prefix:

    * ``"sha256p1:<hex>"`` — HMAC-SHA256 keyed with ``settings.API_KEY_PEPPER``.
      Produced for every new key once a pepper is configured.
    * ``"sha256:<hex>"`` — the original bare digest. Still produced when no
      pepper is configured, and still *accepted* on lookup either way.

    SA-34 (SYSTEMAUDIT-2026-08-27 §4.6 F11): a bare SHA-256 of a 40-character
    random key is not brute-forceable, but it is also not defence in depth — an
    attacker with a database dump can test candidate keys entirely offline. A
    pepper stored outside the database (env/secret manager, never in a column)
    means a stolen dump alone is not enough.

    The version prefix is what makes the rollout non-breaking: see
    :func:`verify_api_key_hash_candidates` and the note on
    :meth:`AuthenticationService.validate_api_key`.
    """
    pepper = _api_key_pepper()
    if not pepper:
        return f"sha256:{hashlib.sha256(plaintext.encode('utf-8')).hexdigest()}"
    digest = hmac.new(
        pepper.encode("utf-8"), plaintext.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return f"sha256p1:{digest}"


def hash_api_key_legacy(plaintext: str) -> str:
    """Return the pre-SA-34 unpeppered hash ``"sha256:<hex>"``.

    Kept as an explicit function (rather than an inline branch) because it is
    only ever used to *recognise* keys issued before a pepper was configured —
    never to create new ones.
    """
    return f"sha256:{hashlib.sha256(plaintext.encode('utf-8')).hexdigest()}"


def api_key_hash_candidates(plaintext: str) -> tuple[str, ...]:
    """Return every stored-hash form ``plaintext`` could legitimately match.

    With a pepper configured this is ``(peppered, legacy)``: keys minted before
    the pepper was introduced are stored unpeppered and CANNOT be re-hashed
    (the plaintext is not recoverable), so they must keep authenticating until
    they are rotated. Without a pepper it is just the legacy form.

    ROLLOUT (SA-34): configuring ``API_KEY_PEPPER`` peppers new keys only.
    Existing keys stay valid in their old form and are only upgraded by being
    revoked and re-created. Until every key has been rotated the fleet is
    mixed, and the old rows carry exactly the pre-fix risk. Operators who want
    the guarantee immediately must force a key rotation; ``manage.py
    cleanup_revoked_api_keys`` helps clean up afterwards.
    """
    peppered = hash_api_key(plaintext)
    legacy = hash_api_key_legacy(plaintext)
    if peppered == legacy:
        return (legacy,)
    return (peppered, legacy)


def generate_api_key_plaintext() -> str:
    """Generate a new plaintext key ``reqlo_<40 chars>`` (REQ-L3-AT001-003)."""
    body = "".join(secrets.choice(_API_KEY_ALPHABET) for _ in range(_API_KEY_RANDOM_LEN))
    return f"{_API_KEY_PREFIX}{body}"


def load_api_key_policy_row(api_key_id: UUID) -> dict[str, Any] | None:
    """Return the MCP policy fields of one API key, or ``None`` if it is gone.

    This is the application-layer seam for the MCP server's manifest curation
    (``scope`` / ``tool_groups``, see :mod:`mcp_server.api_key_policy`):
    ADR-01 forbids the ``mcp_server`` root from touching the ORM itself, so
    that module shapes the row instead of reading it.

    ``unscoped`` is deliberate and safe here. The caller has already
    authenticated the key (``validate_api_key``) and passes the primary key
    taken from that validated credential, so no application-level tenant
    filter is needed — the request runs with the key's own tenant context
    armed and the database RLS policy still applies as a backstop (ADR-PL-03).
    An unarmed read simply returns no row, which degrades downstream to the
    permissive default policy and gains no capability.
    """
    return (
        ApiKey.unscoped.filter(id=api_key_id)
        .values("scope", "tool_groups")
        .first()
    )


def resolve_api_key_actor_type(*, principal_type: str, scope: str | None) -> str:
    """Return the actor type a validated API key acts under (#1987).

    An ``agent``-principal key is an agent by construction. A ``user``-principal
    key issued with the explicit ``author`` capability scope is a machine/plugin
    producer: it must resolve to ``actor_type="agent"`` so the ADR-019 M2 stamp
    (``TraceLinkService`` keys off that flag) and the agent self-confirm block
    apply to its proposals. The plugin key in #1987 is exactly this shape.

    Every other scope keeps the historical ``user`` actor type. In particular
    the legacy default ``write`` is deliberately *not* reclassified: it is the
    widest tier and is used by ordinary owner credentials, so changing it would
    relabel every existing key. A read-only key never produces either way.
    Bearer sessions never reach this helper — they are stamped as users in the
    JWT path.

    Args:
        principal_type: The key's stored ``principal_type`` column.
        scope: The key's stored capability scope (normalised case-insensitively).
    """
    if principal_type == PRINCIPAL_TYPE_AGENT:
        return PRINCIPAL_TYPE_AGENT
    if normalize_api_key_scope(scope) == API_KEY_SCOPE_AUTHOR:
        return PRINCIPAL_TYPE_AGENT
    return PRINCIPAL_TYPE_USER


class AuthenticationService:
    """Identity validation and API-key lifecycle (COMP-AT-001).

    Stateless across calls; the only state is the database. JWT verification
    parameters (secret/issuer/audience) are read from Django settings so the
    component carries no hard-coded secrets (no secrets in code).
    """

    def __init__(
        self,
        *,
        jwt_secret: str | None = None,
        jwt_issuer: str | None = None,
        jwt_audience: str | None = None,
    ) -> None:
        # Fall back to settings; never embed a default secret in code.
        self._jwt_secret = jwt_secret if jwt_secret is not None else getattr(
            settings, "AUTH_JWT_SECRET", None
        )
        self._jwt_issuer = jwt_issuer if jwt_issuer is not None else getattr(
            settings, "AUTH_JWT_ISSUER", None
        )
        self._jwt_audience = jwt_audience if jwt_audience is not None else getattr(
            settings, "AUTH_JWT_AUDIENCE", None
        )

    # -- Bearer token (IF-AT-EXT-IN-001) ----------------------------------

    def validate_bearer_token(self, token: str) -> IdentityClaims:
        """Validate a JWT and build :class:`IdentityClaims` (REQ-L3-AT001-001).

        Args:
            token: The raw JWT (without the ``Bearer `` prefix).

        Returns:
            Immutable identity claims asserted by the token.

        Raises:
            AuthenticationFailed: ``invalid_token`` / ``invalid_signature`` /
                ``token_expired`` per the decode result, or ``invalid_token`` if
                mandatory claims are missing or the token is a refresh token
                (GitHub #135 — refresh tokens must never authenticate a request,
                only ``POST /auth/refresh/`` accepts them).
        """
        if not self._jwt_secret:
            # Misconfiguration must not silently authenticate anyone.
            raise AuthenticationFailed("invalid_token")

        claims = decode_jwt(
            token,
            secret=self._jwt_secret,
            issuer=self._jwt_issuer,
            audience=self._jwt_audience,
        )

        # Refresh tokens carry typ="refresh" and must be rejected here — they
        # are only valid at the dedicated refresh endpoint (GitHub #135).
        if claims.get("typ") == "refresh":
            raise AuthenticationFailed("invalid_token")

        try:
            user_id = UUID(str(claims["user_id"]))
            tenant_id = UUID(str(claims["tenant_id"]))
        except (KeyError, ValueError) as exc:
            raise AuthenticationFailed("invalid_token") from exc

        roles = tuple(str(r).lower() for r in claims.get("roles", []))
        return IdentityClaims(
            user_id=user_id,
            tenant_id=tenant_id,
            roles=roles,
            auth_method=AuthMethod.BEARER_TOKEN,
            api_key_id=None,
            amr=self._amr_from_claims(claims),
        )

    @staticmethod
    def _amr_from_claims(claims: Mapping[str, Any]) -> tuple[str, ...]:
        """Return the ``amr`` claim of a token, defaulting to ``("pwd",)``.

        Backward compatibility (WP E3.3): every access/refresh token minted
        before the claim existed authenticated with a password, so a missing
        claim reads as ``("pwd",)`` rather than ``()``. Reporting ``()`` would
        make an old — and perfectly valid — token look like an API key to the
        second-factor gates and would silently change the meaning of existing
        sessions.

        Values are lower-cased and de-duplicated (RFC 8176 names are
        case-insensitive), non-string entries are dropped, and an empty list is
        treated like an absent claim: a malformed claim must never be *more*
        permissive than no claim at all.
        """
        raw = claims.get("amr")
        if not isinstance(raw, (list, tuple)):
            return ("pwd",)
        values: list[str] = []
        for entry in raw:
            if isinstance(entry, str):
                value = entry.strip().lower()
                if value and value not in values:
                    values.append(value)
        return tuple(values) or ("pwd",)

    # -- Refresh token (GitHub #135) ---------------------------------------

    def validate_refresh_token(self, token: str) -> tuple[UUID, UUID]:
        """Validate a refresh JWT and return ``(user_id, tenant_id)``.

        Signature/expiry/``typ`` checks only — it does **not** consult the
        server-side rotation state. Callers that exchange the token must
        additionally call :meth:`rotate_refresh_token`, which is where SA-32's
        reuse detection lives. Kept separate so the two concerns (is this JWT
        authentic? has this JWT already been spent?) stay independently
        testable, and so existing callers of this method keep their contract.

        Distinct from :meth:`validate_bearer_token`: it *requires* the
        ``typ="refresh"`` claim (an access token must not be usable as a
        refresh token) and deliberately returns no roles/claims payload — the
        caller (``RefreshView``) re-resolves fresh roles from the database
        before minting a new access token, avoiding a stale role snapshot on
        a long-lived refresh token (mirrors the workspace-scoped role
        resolution rationale in ``AuthTenancyAuthentication``, GitHub #103).

        Args:
            token: The raw refresh JWT (without the ``Bearer `` prefix).

        Returns:
            ``(user_id, tenant_id)`` asserted by the token.

        Raises:
            AuthenticationFailed: ``invalid_token`` / ``invalid_signature`` /
                ``token_expired`` per the decode result, or ``invalid_token``
                if mandatory claims are missing or ``typ`` is not ``"refresh"``.
        """
        if not self._jwt_secret:
            raise AuthenticationFailed("invalid_token")

        claims = decode_jwt(
            token,
            secret=self._jwt_secret,
            issuer=self._jwt_issuer,
            audience=self._jwt_audience,
        )

        if claims.get("typ") != "refresh":
            raise AuthenticationFailed("invalid_token")

        try:
            user_id = UUID(str(claims["user_id"]))
            tenant_id = UUID(str(claims["tenant_id"]))
        except (KeyError, ValueError) as exc:
            raise AuthenticationFailed("invalid_token") from exc

        return user_id, tenant_id

    def read_refresh_amr(self, token: str) -> tuple[str, ...]:
        """Return the ``amr`` claim of an *already validated* refresh token.

        Separated from :meth:`validate_refresh_token` on purpose: that method's
        ``(user_id, tenant_id)`` tuple is a published contract with several
        callers, while ``amr`` is only needed by ``POST /auth/refresh/`` to
        carry the second-factor fact into the rotated pair (WP E3.3). The token
        is decoded again, so callers must pass a token that has already passed
        :meth:`validate_refresh_token`; a forged token cannot reach here.

        Legacy refresh tokens (minted before the claim existed) read as
        ``("pwd",)`` — see :meth:`_amr_from_claims`.

        Args:
            token: The raw refresh JWT (without the ``Bearer `` prefix).

        Returns:
            The normalised ``amr`` values, never empty.

        Raises:
            AuthenticationFailed: ``invalid_token`` if the token cannot be
                decoded or its secret is not configured.
        """
        if not self._jwt_secret:
            raise AuthenticationFailed("invalid_token")
        claims = decode_jwt(
            token,
            secret=self._jwt_secret,
            issuer=self._jwt_issuer,
            audience=self._jwt_audience,
        )
        return self._amr_from_claims(claims)

    def read_refresh_session_id(self, token: str) -> UUID:
        """Return the ``sid`` (rotation-family) claim of a valid refresh token.

        GitHub #1739: ``POST /auth/password/change/`` must keep the *current*
        session alive while revoking every other one. The access token carries
        no ``sid`` (only ``user_id``/``tenant_id``/``roles``/``amr``), so the
        endpoint reads the ``reqogniloom_refresh`` cookie and resolves its
        family id here — never from the request body, which a caller could use
        to exempt someone else's session.

        Validation is done here rather than by the caller, unlike
        :meth:`read_refresh_amr`: the ``sid`` is used to *exempt* a family from
        revocation, so an unvalidated value would be a privilege decision on an
        unverified claim. The token must decode with the configured secret and
        carry ``typ == "refresh"`` (the same check
        :meth:`validate_refresh_token` performs).

        Args:
            token: The raw refresh JWT (without the ``Bearer `` prefix).

        Returns:
            The ``sid`` claim as a UUID.

        Raises:
            AuthenticationFailed: ``invalid_token`` if the secret is not
                configured, the token does not decode, ``typ`` is not
                ``"refresh"``, or the ``sid`` claim is missing/malformed.
        """
        if not self._jwt_secret:
            raise AuthenticationFailed("invalid_token")

        claims = decode_jwt(
            token,
            secret=self._jwt_secret,
            issuer=self._jwt_issuer,
            audience=self._jwt_audience,
        )

        if claims.get("typ") != "refresh":
            raise AuthenticationFailed("invalid_token")

        try:
            return UUID(str(claims["sid"]))
        except (KeyError, ValueError) as exc:
            raise AuthenticationFailed("invalid_token") from exc

    def resolve_active_user(self, user_id: UUID, tenant_id: UUID) -> User | None:
        """Return the active user identified by ``(user_id, tenant_id)``.

        Used by ``RefreshView`` (GitHub #135) after a refresh token validates,
        to re-check that the account still exists/is active/still belongs to
        that tenant before minting a new access token — keeps the direct
        ``persistence.models`` query out of the view layer (architecture
        convention: no direct ORM access in DRF views).

        Args:
            user_id: The ``user_id`` claim from a validated refresh token.
            tenant_id: The ``tenant_id`` claim from a validated refresh token.

        Returns:
            The matching active :class:`~persistence.models.User`, or ``None``
            if no such active user exists in that tenant.
        """
        from persistence.models import User  # local import avoids circular dep

        return User.objects.filter(
            id=user_id, tenant_id=tenant_id, is_active=True
        ).first()

    # -- Refresh-token rotation with reuse detection (SA-32) ---------------

    def rotate_refresh_token(self, token: str) -> UUID:
        """Spend the refresh token in *token* and return its family id.

        SYSTEMAUDIT-2026-08-27 §4.6 F7. Implements the OAuth 2.0 BCP §4.13.2
        refresh-token-rotation scheme:

        * a token may be exchanged **exactly once**;
        * presenting an already-spent token means two parties hold it — the
          legitimate client and whoever stole it. Since the server cannot tell
          them apart, the entire family (this login and every token rotated out
          of it) is revoked and both are forced to re-authenticate.

        The row is claimed under ``select_for_update`` inside a transaction, so
        two concurrent exchanges of the same token cannot both succeed: the
        loser sees ``used_at`` already set and trips reuse detection.

        KNOWN FALSE-POSITIVE — multiple browser tabs
        ---------------------------------------------
        Cookies are shared across tabs but the SPA's single-flight refresh guard
        (``frontend/src/api/client.ts``) is per JS context. Two tabs hitting a
        401 at the same moment therefore issue two refreshes with the *same*
        cookie; one wins and the other is indistinguishable from a replay, so
        strict detection logs both tabs out.

        ``AUTH_REFRESH_REUSE_GRACE_SECONDS`` (default ``0`` = strict, the
        behaviour this finding asked for) tolerates a replay that arrives within
        N seconds of the legitimate rotation: the family survives and the caller
        gets a fresh token in it. Setting it trades a narrow detection window —
        a thief replaying within N seconds of the real user goes unnoticed, and
        they already held a usable token — for not logging multi-tab users out.
        Deploy strict first and only raise it if the false positive is observed.

        Args:
            token: The raw refresh JWT. Must already have passed
                :meth:`validate_refresh_token`.

        Returns:
            The ``session_id`` (family) the caller should mint the replacement
            token into, so the chain stays linked.

        Raises:
            AuthenticationFailed: ``invalid_token`` if the token carries no
                rotation claims, has no matching row, or was already
                spent/revoked. The code is deliberately the same in all cases —
                the caller clears the cookies and the client re-authenticates,
                and a distinct "you are being replayed" code would only tell an
                attacker that their theft was noticed.
        """
        if not self._jwt_secret:
            raise AuthenticationFailed("invalid_token")

        claims = decode_jwt(
            token,
            secret=self._jwt_secret,
            issuer=self._jwt_issuer,
            audience=self._jwt_audience,
        )
        try:
            jti = UUID(str(claims["jti"]))
        except (KeyError, ValueError) as exc:
            # Pre-SA-32 tokens carry no ``jti``. They cannot be reuse-checked,
            # and silently accepting them would keep the vulnerability alive
            # for the whole 30-day refresh TTL after deploy. Rejecting forces
            # one re-login per active session at rollout — see the migration
            # note in auth_tenancy/migrations for the operational impact.
            raise AuthenticationFailed("invalid_token") from exc

        # The rejection is raised *after* the transaction commits, never inside
        # it: raising within ``atomic()`` rolls the block back, which would undo
        # the very family revocation that reuse detection just performed and
        # leave the leaked session alive. The outcome is therefore recorded
        # here and acted on below.
        reuse_detected: tuple[UUID, UUID] | None = None
        session_id: UUID | None = None

        with transaction.atomic():
            # claim via the SECURITY DEFINER function: this runs on the public
            # /auth/refresh/ endpoint, before any tenant context exists, so the
            # read must escape the staged RLS policy on at_refresh_token (#1182).
            # The function's SELECT ... FOR UPDATE takes the row lock in this
            # transaction, exactly like the previous select_for_update(): the
            # loser of a concurrent exchange observes ``used_at`` and trips
            # detection rather than both sides succeeding.
            record: RefreshTokenState | None = claim_refresh_token(jti)
            if record is None:
                # Signature was valid, so we issued this token — but its row is
                # gone (purged after expiry, or the family was hard-deleted).
                # Treat as unusable rather than trusting the stateless claim.
                pass
            elif record.revoked_at is not None:
                # Family already burned (earlier reuse, or logout). Checked
                # FIRST: a revoked row usually also carries ``used_at``, and the
                # grace branch below must never resurrect a burned family.
                pass
            elif record.used_at is not None and self._within_reuse_grace(record):
                # Concurrent refresh from a second browser tab sharing the same
                # cookie jar, not a theft — see the multi-tab note above. Hand
                # out a fresh token in the same family instead of burning it.
                logger.info(
                    "Refresh-token replay within the %.1fs grace window "
                    "(user=%s session=%s) — treated as a concurrent client, "
                    "not as reuse.",
                    _reuse_grace_seconds(),
                    record.user_id,
                    record.session_id,
                )
                session_id = record.session_id
            elif record.used_at is not None:
                # === Reuse detected === Burn the whole family, inside this same
                # transaction so no concurrent rotation can slip a fresh token
                # into the family between detection and revocation.
                self._revoke_refresh_family(
                    record.session_id, reason="reuse_detected"
                )
                reuse_detected = (record.user_id, record.session_id)
            else:
                spend_refresh_token(jti)
                session_id = record.session_id

        if reuse_detected is not None:
            logger.warning(
                "Refresh-token reuse detected — revoked session family "
                "(user=%s session=%s). Both the legitimate client and the "
                "holder of the replayed token must re-authenticate.",
                reuse_detected[0],
                reuse_detected[1],
            )
        if session_id is None:
            raise AuthenticationFailed("invalid_token")
        return session_id

    @staticmethod
    def _within_reuse_grace(record: RefreshTokenState) -> bool:
        """Return whether *record* was spent inside the concurrency grace window.

        Zero (the default) disables the window entirely, which is the strict
        reuse-detection behaviour. See :meth:`rotate_refresh_token` for why the
        window exists and what it costs.
        """
        grace = _reuse_grace_seconds()
        if grace <= 0 or record.used_at is None:
            return False
        age = (datetime.now(tz=UTC) - record.used_at).total_seconds()
        return 0 <= age <= grace

    @staticmethod
    def _revoke_refresh_family(session_id: UUID, *, reason: str) -> int:
        """Revoke every still-live token in *session_id*. Returns the count.

        Runs through the SECURITY DEFINER function
        ``public.auth_revoke_refresh_family`` (#1182): the family burn happens
        on the public login/refresh/logout paths, before any tenant context
        exists, so a direct ``UPDATE`` would be silently reduced to zero rows
        under the staged policy on ``at_refresh_token``.
        """
        return revoke_refresh_family(session_id, reason)

    def revoke_refresh_token(self, token: str) -> None:
        """Revoke the family of *token* — best effort, used on logout.

        Logout is a client-initiated end of session, so the family must die with
        it; otherwise a refresh token captured before logout would outlive the
        session it belonged to. Never raises: a logout must succeed even when
        the presented cookie is malformed, expired or already revoked.

        Args:
            token: The raw refresh JWT from the request cookie.
        """
        if not self._jwt_secret or not token:
            return
        try:
            claims = decode_jwt(
                token,
                secret=self._jwt_secret,
                issuer=self._jwt_issuer,
                audience=self._jwt_audience,
            )
            session_id = UUID(str(claims["sid"]))
        except Exception:  # noqa: BLE001 — expired/forged/legacy cookie; nothing to revoke
            # Expired/forged/legacy cookie — nothing to revoke.
            return
        self._revoke_refresh_family(session_id, reason="logout")

    # -- API key (IF-AT-EXT-IN-002) ---------------------------------------

    def validate_api_key(self, plaintext: str) -> IdentityClaims:
        """Validate an API key in constant time (REQ-L3-AT001-002).

        The lookup is served by the ``SECURITY DEFINER`` function
        ``public.auth_api_key_lookup`` (issue #1136, IC-1a), not by
        ``ApiKey.unscoped``: the credential lookup runs before any tenant
        context exists, so it must escape the new staged RLS policy on
        ``at_api_key``. The function returns the row; the decision stays here —
        the stored hash is re-verified with ``hmac.compare_digest`` so it never
        short-circuits on a partial match.

        Args:
            plaintext: The raw API key (e.g. ``reqlo_...``).

        Returns:
            Immutable identity claims for the key's user and tenant.

        Raises:
            AuthenticationFailed: ``invalid_api_key`` (unknown / not matching) or
                ``api_key_revoked`` / ``api_key_expired``.
        """
        # SA-34: a key may be stored peppered (new) or unpeppered (issued
        # before API_KEY_PEPPER was configured). Both forms are looked up in one
        # indexed query; only ``hash_api_key`` decides which form new keys get.
        candidates = api_key_hash_candidates(plaintext)
        # Explicit column list (no ``SELECT *``) so the positional mapping to
        # ``ApiKeyLookupRow`` is stable and auditable (IC-1a-caller, F-06).
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id, user_id, key_hash, revoked_at, expires_at, "
                "principal_type, scope, workspace_ids, agent_label, tenant_id, "
                "user_is_active FROM public.auth_api_key_lookup(%s)",
                [list(candidates)],
            )
            row = cursor.fetchone()
        if row is None:
            raise AuthenticationFailed("invalid_api_key")
        # ``workspace_ids`` is jsonb; a raw cursor hands it back as text, so it
        # is decoded before the assembled row is validated.
        values = list(row)
        values[7] = _coerce_workspace_ids(values[7])
        api_key = ApiKeyLookupRow(*values)

        # Defensive re-verification in constant time (REQ-L3-AT001-002). Every
        # candidate is compared so the loop does not exit early on the first
        # mismatch, preserving the constant-time property across both forms.
        matched = False
        for candidate in candidates:
            matched |= hmac.compare_digest(api_key.key_hash, candidate)
        if not matched:
            raise AuthenticationFailed("invalid_api_key")

        if api_key.revoked_at is not None:
            raise AuthenticationFailed("api_key_revoked")

        # ``ApiKeyLookupRow`` carries the raw column, so expire is computed here
        # exactly as ``ApiKey.is_expired`` did (NULL = never expires).
        if api_key.expires_at is not None and api_key.expires_at <= django_timezone.now():
            # E2.1: a key with a hard expiry stops authenticating the moment it
            # passes, exactly like a revoked one. Distinct error code so the
            # caller can tell "rotate me" from "you were cut off".
            raise AuthenticationFailed("api_key_expired")

        if api_key.tenant_id is None:
            # Key valid but user has no tenant -> resolution will fail downstream.
            raise AuthenticationFailed("invalid_api_key")

        if not api_key.user_is_active:
            # Fix round 3 (C-2): a deactivated user's API key must stop
            # authenticating immediately, mirroring `resolve_active_user`
            # (bearer-token refresh path) and the login path, both of which
            # already reject inactive users. Without this, deactivation had
            # no effect on MCP access: the key kept validating, and
            # `is_tenant_admin()`/role resolution still (before this same
            # fix round) returned True for the deactivated admin, letting
            # them undo their own deactivation via MCP.
            raise AuthenticationFailed("invalid_api_key")

        if api_key.principal_type == PRINCIPAL_TYPE_AGENT and (
            normalize_api_key_scope(api_key.scope) is None
            or not isinstance(api_key.workspace_ids, list)
            or not api_key.workspace_ids
            or api_key.expires_at is None
        ):
            raise AuthenticationFailed("invalid_api_key")

        return IdentityClaims(
            user_id=api_key.user_id,
            tenant_id=api_key.tenant_id,
            roles=(),  # roles are resolved by AuthorizationService from UserRole.
            auth_method=AuthMethod.API_KEY,
            api_key_id=api_key.id,
            actor_type=resolve_api_key_actor_type(
                principal_type=api_key.principal_type, scope=api_key.scope
            ),
            agent_label=api_key.agent_label,
            scope=api_key.scope,
            api_key_workspace_ids=tuple(
                str(w) for w in (api_key.workspace_ids or [])
            ),
        )

    # -- Lifecycle (REQ-L3-AT001-003) -------------------------------------

    def create_api_key(
        self,
        *,
        user_id: UUID,
        tenant_id: UUID,
        name: str,
        principal_type: str = PRINCIPAL_TYPE_USER,
        agent_label: str = "",
        scope: str | None = None,
        workspace_ids: list[str] | None = None,
        expires_at: datetime | None = None,
        tool_groups: list[str] | None = None,
        capture_enabled: bool = False,
    ) -> ApiKeyCreationResult:
        """Create an API key and return its plaintext exactly once.

        Args:
            user_id: Owner user primary key.
            tenant_id: Tenant the key belongs to.
            name: Human-readable label.
            tool_groups: Optional MCP tool-group prefixes to advertise in
                ``tools/list``. Catalogue curation only — it does not restrict
                what the key may execute (see ``ApiKey.tool_groups``).

        Returns:
            :class:`ApiKeyCreationResult` containing the one-time plaintext.

        Raises:
            ValueError: If an agent key has an invalid lifecycle configuration,
                or if the user already has ``MAX_ACTIVE_API_KEYS_PER_USER``
                active keys.
            ApiKeyPolicyError: A staff owner under
                ``MFA_STAFF_ENFORCEMENT=required`` supplied no strictly future,
                timezone-aware ``expires_at`` (WP E3.6). Subclass of
                ``ValueError`` and carries ``field="expires_at"``.
        Scope bound (#1608): ``scope`` is *not* validated against the owner's
        rights here. This method has no actor — it is the credential writer, and
        its callers range from the issuing endpoint to seeding/ops code that
        mints a key for a user whose roles are provisioned afterwards. The
        bound belongs to the authenticated boundary, where caller == owner is
        guaranteed: ``POST /api/v1/api-keys/`` calls
        :func:`auth_tenancy.resource_scope.api_key_scope_creation_denial` and
        answers 403 ``PERMISSION_DENIED``. Any future surface that issues keys
        must call the same helper before reaching this method.

        SA-39 (Systemaudit 2026-08-27 §4.1 #11): count-then-create is a
        time-of-check/time-of-use window — N parallel requests all read
        ``max_active - 1`` and all create, so the cap is exceeded by exactly the
        concurrency. The owning ``User`` row is therefore locked for the whole
        check-and-create span. Locking the *user* rather than the existing keys
        is deliberate: a ``SELECT ... FOR UPDATE`` over the ApiKey rows locks
        nothing when the user has no keys yet, which is precisely the case where
        two requests could both create the first key. The lock is held only for
        two statements and is per user, so it serialises nothing else.
        """
        if principal_type not in (PRINCIPAL_TYPE_USER, PRINCIPAL_TYPE_AGENT):
            raise ValueError("API key principal_type must be 'user' or 'agent'.")

        effective_scope = "write" if scope is None else scope
        effective_workspace_ids: list[str] = []

        if principal_type == PRINCIPAL_TYPE_AGENT:
            normalized_scope = normalize_api_key_scope(scope)
            if normalized_scope is None:
                raise ValueError(AGENT_SCOPE_REQUIRED_MESSAGE)
            effective_scope = normalized_scope

            # ``canonical_workspace_ids`` is shared with the REST request
            # serializer (#1439), so the fence rule exists exactly once.
            # An empty fence is deliberately valid: it makes the agent key
            # global (tenant-wide) instead of pinning it to workspaces.
            if workspace_ids:
                canonical_ids = canonical_workspace_ids(workspace_ids)
                if canonical_ids is None:
                    raise ValueError(AGENT_WORKSPACE_FENCE_INVALID_MESSAGE)
                effective_workspace_ids = canonical_ids

            if not is_future_timezone_aware(expires_at):
                raise ValueError(AGENT_EXPIRY_REQUIRED_MESSAGE)
        else:
            effective_workspace_ids = list(workspace_ids or [])

        # #606: configurable via settings (env var) so CI/CD environments that
        # provision a key per agent/QA-run aren't stuck with the fixed default.
        max_active = getattr(
            settings,
            "MAX_ACTIVE_API_KEYS_PER_USER",
            _DEFAULT_MAX_ACTIVE_API_KEYS_PER_USER,
        )

        # Deferred import: this module keeps ``persistence.models`` out of its
        # import graph (see the TYPE_CHECKING block above).
        from persistence.models import User

        with transaction.atomic():
            # Serialise concurrent creations for this user. ``User`` is not a
            # TenantScopedModel (it is an identity root, like ``Tenant``), so
            # ``objects`` carries no tenant filter and needs none here: the pk
            # is the authenticated caller's own user id.
            owner = User.objects.select_for_update().filter(pk=user_id).first()

            # WP E3.6 (provisional ENT-E8 = A): a staff key created while a
            # second factor is mandatory must expire. The session that minted it
            # may end long before the key does, and an indefinite key would make
            # that session's second factor a one-time check instead of a
            # standing property of the credential. Enforced here (not only in
            # the serializer) so every entry point — REST, MCP, management
            # command — answers the same way.
            if owner is not None and (
                owner.is_staff or owner.is_superuser
            ):
                from .mfa import enforcement_mode

                if enforcement_mode() == "required" and not is_future_timezone_aware(
                    expires_at
                ):
                    raise ApiKeyPolicyError(
                        STAFF_EXPIRY_REQUIRED_MESSAGE, field="expires_at"
                    )

            now = datetime.now(UTC)
            # One read serves both the cap check and the error detail (#2463):
            # the active keys are at most ``max_active`` rows, so listing them
            # is cheaper than a second query when the limit is hit.
            active_keys = list(
                ApiKey.unscoped.filter(user_id=user_id, revoked_at__isnull=True)
                .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
                .order_by("created_at")
                .values("id", "name", "created_at", "last_used_at")
            )
            if len(active_keys) >= max_active:
                raise ApiKeyLimitError(
                    f"User already has the maximum of {max_active} active API keys.",
                    active_keys=[
                        {
                            "id": str(row["id"]),
                            "name": row["name"],
                            "created_at": row["created_at"].isoformat()
                            if row["created_at"]
                            else None,
                            "last_used_at": row["last_used_at"].isoformat()
                            if row["last_used_at"]
                            else None,
                        }
                        for row in active_keys
                    ],
                )

            plaintext = generate_api_key_plaintext()
            effective_tool_groups = [
                str(prefix) for prefix in (tool_groups or []) if str(prefix).strip()
            ]
            api_key = ApiKey.unscoped.create(
                user_id=user_id,
                tenant_id=tenant_id,
                name=name,
                key_hash=hash_api_key(plaintext),
                principal_type=principal_type,
                agent_label=agent_label,
                scope=effective_scope,
                workspace_ids=effective_workspace_ids,
                expires_at=expires_at,
                tool_groups=effective_tool_groups,
                # ADR-032 D2: the capture right, granted explicitly at
                # creation. Default False keeps every pre-existing caller's
                # behaviour byte-identical.
                capture_enabled=bool(capture_enabled),
            )
        return ApiKeyCreationResult(
            api_key_id=api_key.id,
            name=name,
            plaintext=plaintext,
            scope=effective_scope,
            tool_groups=tuple(effective_tool_groups),
        )

    def list_api_keys(self, *, user_id: UUID) -> list[dict[str, object]]:
        """List a user's API keys as metadata only — never the plaintext."""
        keys = ApiKey.unscoped.filter(user_id=user_id).order_by("created_at")
        return [
            {
                "id": str(k.id),
                "name": k.name,
                "created_at": k.created_at.isoformat() if k.created_at else None,
                "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
                "revoked": k.revoked_at is not None,
                "principal_type": k.principal_type,
                "agent_label": k.agent_label,
                "scope": k.scope,
                "tool_groups": list(k.tool_groups or []),
                "workspace_ids": list(k.workspace_ids or []),
                # #2456: the capture right is a per-key privacy switch, so the
                # owner must be able to see (and audit) it, not only a DB admin.
                "capture_enabled": bool(k.capture_enabled),
                "expires_at": k.expires_at.isoformat() if k.expires_at else None,
                "expired": k.is_expired,
            }
            for k in keys
        ]

    def set_api_key_capture_enabled(
        self,
        *,
        api_key_id: UUID,
        enabled: bool,
        user_id: UUID | None = None,
    ) -> None:
        """Grant or withdraw the ADR-032 capture right on a key (#2456).

        Owner-scoped like :meth:`revoke_api_key`: when ``user_id`` is given the
        key must belong to that user, and a missing/foreign key answers the
        same ``AuthenticationFailed`` so existence is not disclosed.

        Effective immediately: every MCP call re-reads the key row during
        authentication, so there is no cached copy to invalidate.
        """
        # Tenant-scoped manager on purpose (not ``unscoped``): the REST view is
        # authenticated, so the tenant context is armed, and the #1184 R-3 guard
        # stays satisfied without a new reviewed unscoped reader.
        api_key = ApiKey.objects.filter(id=api_key_id).first()
        if api_key is None:
            raise AuthenticationFailed("invalid_api_key")
        if user_id is not None and api_key.user_id != user_id:
            raise AuthenticationFailed("invalid_api_key")
        if bool(api_key.capture_enabled) != bool(enabled):
            api_key.capture_enabled = bool(enabled)
            api_key.save(update_fields=["capture_enabled", "modified_at"])

    def revoke_api_key(self, *, api_key_id: UUID, user_id: UUID | None = None) -> None:
        """Revoke a key; effective immediately for subsequent requests.

        Args:
            api_key_id: UUID of the key to revoke.
            user_id: Optional owner user ID; if provided, validates ownership.

        Raises:
            AuthenticationFailed: ``invalid_api_key`` if the key does not exist,
                if user_id is provided and does not match the key's owner.
        """
        api_key = ApiKey.unscoped.filter(id=api_key_id).first()
        if api_key is None:
            raise AuthenticationFailed("invalid_api_key")
        if user_id is not None and api_key.user_id != user_id:
            raise AuthenticationFailed("invalid_api_key")
        if api_key.revoked_at is None:
            api_key.revoked_at = datetime.now(UTC)
            api_key.save(update_fields=["revoked_at", "modified_at"])

    def purge_revoked_api_keys(self, *, user_id: UUID) -> list[dict[str, object]]:
        """Hard-delete the caller's already-revoked keys; return what was removed.

        Revoking (``DELETE /api/v1/api-keys/<id>/``) is the security step and
        stays a soft delete so the row remains evidence. Purging only clears
        rows that are already dead: ``GET /api/v1/api-keys/`` keeps every
        revoked row forever, so a long-lived account accumulates pages of them
        that the UI can neither hide nor remove — and the active-key cap error
        ("maximum of N active API keys") then names keys the caller cannot find
        in the list. Active (non-revoked) keys are never touched: a working
        credential has to be revoked first.

        Scoped to ``user_id`` like :meth:`revoke_api_key`: another user's keys
        — including their revoked rows — are never visible here.
        """
        with transaction.atomic():
            rows = list(
                ApiKey.unscoped.filter(
                    user_id=user_id, revoked_at__isnull=False
                ).values("id", "name", "scope", "principal_type", "revoked_at")
            )
            if rows:
                ApiKey.unscoped.filter(id__in=[row["id"] for row in rows]).delete()
        return [
            {
                "id": str(row["id"]),
                "name": row["name"],
                "scope": row["scope"],
                "principal_type": row["principal_type"],
                "revoked_at": row["revoked_at"].isoformat() if row["revoked_at"] else None,
            }
            for row in rows
        ]


__all__ = [
    "ApiKeyCreationResult",
    "ApiKeyLimitError",
    "ApiKeyPolicyError",
    "AuthenticationService",
    "api_key_hash_candidates",
    "generate_api_key_plaintext",
    "hash_api_key",
    "hash_api_key_legacy",
    "resolve_api_key_actor_type",
]
