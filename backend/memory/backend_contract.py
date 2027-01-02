"""Provider-agnostic contract for the memory backend port.

Extracted from :mod:`memory.backends` (facade) so the contract vocabulary,
value objects and the :class:`MemoryBackend` ABC can be imported without
pulling in the default pgvector implementation (ORM models, embedding
provider, pgvector distance operators). ``memory.backends`` re-exports every
name defined here unchanged, so all existing imports keep working and object
identity is preserved.

No import from :mod:`memory.backends` lives here -- the dependency direction is
strictly one-way (``backends`` -> ``backend_contract``).
"""
from __future__ import annotations

import os
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar, Literal, Union
from uuid import UUID

from memory.relevance import MEMORY_DEFAULT_MIN_SCORE


#: Q1 preference key (global + workspace levels) holding the memory search
#: relevance floor as a decimal string in ``[0, 1]`` (#2261). Registered in
#: ``memory.apps``; a value of ``0`` disables the floor.
SEARCH_MIN_SCORE_KEY = "memory.search.min_score"

#: Sane default floor applied when the caller passes no ``min_score`` (#2261).
#: Cosine similarity of unrelated sentence embeddings clusters around zero, so
#: a floor above it turns "the nearest ten rows, whatever they are" into an
#: honest empty list. Configurable through :data:`SEARCH_MIN_SCORE_KEY`.
DEFAULT_SEARCH_MIN_SCORE = MEMORY_DEFAULT_MIN_SCORE


#: Identifier of a persisted memory entry, as issued by the *active* backend.
#:
#: Every backend's :meth:`MemoryBackend.write` issues ReqogniLoom's own UUID
#: primary key (``MemoryEntry.id``). ``MemoryEntryId`` still admits ``str``
#: because a raw external id (e.g. a 21-character Honcho nanoid carried in
#: ``MemoryEntry.backend_ref``) is a legitimate input to
#: :meth:`MemoryBackend.delete_entry`/``forget``: those resolve it defensively
#: by ``backend_ref`` when it is not parseable as a UUID. Consumers must treat
#: it as an opaque token: stringify it for transport (``mcp_server.tools.
#: memory`` already does) and never feed it to a Django ``.filter(id=...)``
#: without first confirming it is UUID-shaped (see :func:`resolve_memory_entry_
#: owner` and ``persistence.identifiers.parse_uuid_or_none``).
MemoryEntryId = Union[UUID, str]

#: The three supported scopes. Kept as a module constant so both backends and
#: ``_scope_filter`` validate against one vocabulary instead of three
#: hand-maintained copies.
VALID_MEMORY_SCOPES = ("user", "workspace", "artifact")

#: Sources :meth:`MemoryBackend.query` can read (Plan A T-A4-3). ``facts`` is
#: the historical behaviour (the engine's stored/derived *conclusions*) and
#: must stay byte-identical to it; ``derived`` reads the backend's
#: message-level (raw messages) recall; ``all`` merges both. A backend whose
#: :attr:`MemoryCapabilities.search_derived` is ``False`` returns an empty list
#: for ``derived``/``all`` and the service answers
#: ``degraded=True, detail="unsupported"`` -- never a silent fall-back to
#: ``facts``, because a caller that asked for ``derived`` must not receive a
#: different answer under the same name.
VALID_QUERY_SOURCES = ("facts", "derived", "all")

#: The ``source`` field type of :meth:`MemoryBackend.query`.
MemoryQuerySource = Literal["facts", "derived", "all"]

#: Reasoning levels :meth:`MemoryBackend.ask` accepts, mirroring the exact
#: vocabulary of ``honcho-ai==2.5.1``'s ``peer.chat(reasoning_level=...)`` (a
#: ``Literal["minimal", "low", "medium", "high", "max"]``). Kept here so the
#: service and the MCP schema validate against one list rather than each
#: re-declaring it; ``None`` (the default) means "let the backend decide",
#: which for Honcho is the SDK's own ``"low"`` default.
VALID_REASONING_LEVELS = ("minimal", "low", "medium", "high", "max")

#: Derivation states reported by :attr:`MemoryDigest.derivation_status` and by
#: the health envelope's ``derivation_status`` key (AP-B5.1, #1155). The
#: vocabulary exists so the answers "derivation happened", "nothing derived
#: (yet)", "derivation demonstrably failed", "this backend cannot derive" and
#: "cannot determine" stay machine-distinguishable -- F9's "down is not empty"
#: discipline applied to the *Deriver* rather than the store, because a
#: healthy backend that never derives is exactly the beta.18 Honcho symptom
#: (#1155) that "degraded=False" alone cannot express:
#:
#: * ``ok`` -- the deriver produced output for the probed scope;
#: * ``none`` -- probed cleanly, no derived output yet (explicit writes may
#:   exist; none of them is derived);
#: * ``failed`` -- a demonstrable failure signal (on Honcho: queue work units
#:   vanished without completing, the #1052 class);
#: * ``unsupported`` -- the backend has no deriver at all (pgvector);
#: * ``unknown`` -- the probe could not determine: engine unreachable, or a
#:   scope-less surface (the health envelope) that cannot name a scope.
VALID_DERIVATION_STATUSES = ("ok", "none", "failed", "unsupported", "unknown")

#: Statuses :meth:`MemoryBackend.consolidate` can report (Plan A T-A4-2). The
#: vocabulary keeps three different answers machine-distinguishable -- the same
#: F9 discipline :data:`VALID_DERIVATION_STATUSES` applies to derivation:
#:
#: * ``scheduled`` -- the backend accepted the consolidation pass (on Honcho:
#:   the dream request was taken by the server; the work itself runs
#:   asynchronously in the engine's Deriver);
#: * ``unsupported`` -- this backend has no consolidation surface at all, so
#:   nothing was attempted (``pgvector``/``qdrant``);
#: * ``failed`` -- the pass could not be requested (unreachable engine, a
#:   transport/SDK error, or a scope the backend cannot address).
VALID_CONSOLIDATION_STATUSES = ("scheduled", "unsupported", "failed")

#: The ``status`` field type of :class:`ConsolidationResult`.
ConsolidationStatus = Literal["scheduled", "unsupported", "failed"]

#: Provenance labels for the backend-neutral admin stats contract (#2728).
#:
#: * ``engine`` -- aggregated from the ACTIVE engine's own API/state (the
#:   external store answered the aggregate itself);
#: * ``store`` -- aggregated from the local ``MemoryEntry`` table, which IS the
#:   backend's canonical store (pgvector, qdrant's canonical rows);
#: * ``mirror`` -- aggregated from the local ``MemoryEntry`` MIRROR of an
#:   external engine whose own aggregate surface is unavailable (Honcho);
#: * ``unavailable`` -- the backend cannot answer stats at all.
#:
#: ``mirror`` and ``store`` are deliberately distinct even though both read the
#: same table: only ``mirror`` means "the external engine may hold entries this
#: table does not know about", so an admin UI can label the number honestly.
VALID_STATS_SOURCES = ("engine", "store", "mirror", "unavailable")

#: Backend-neutral queue/SLO status vocabulary (#2732). ``ok`` = the queue
#: surface answered and shows no breach; ``degraded`` = reachable but a
#: threshold/error signal breached; ``failed`` = a demonstrable failure signal
#: (e.g. the Honcho work-unit accounting gap); ``unsupported`` = this backend
#: has no queue surface; ``unknown`` = the surface exists but could not answer.
VALID_QUEUE_SLO_STATUSES = ("ok", "degraded", "failed", "unsupported", "unknown")

#: Default alert threshold for the queue error rate
#: (``errored / processed``, #2732). Published in every SLO block so operators
#: can see and override the policy; not a backend-measured value.
DEFAULT_SLO_QUEUE_ERROR_RATE_THRESHOLD = 0.10

#: Default alert threshold for the queue backlog (``pending + in_progress``).
#: A static, deliberately generous default; deployments with tighter SLOs
#: override the published thresholds.
DEFAULT_SLO_QUEUE_DEPTH_THRESHOLD = 1000

#: The two summary kinds :meth:`MemoryBackend.session_summaries` can return
#: (Plan A T-A4-5). The engine keeps one short and one long summary per
#: session, each either present or absent; these names are the ``kind`` field
#: of the REST/MCP response, so the port and both adapters cannot drift.
VALID_SESSION_SUMMARY_KINDS = ("short", "long")

#: The ``kind`` field type of :class:`SessionSummary`.
SessionSummaryKind = Literal["short", "long"]

#: Upper bound on how many live facts a digest renders (RFC #1002 F6).
#: A digest is prompt-sized context, not an export: an unbounded rendering would
#: turn one cheap read into a token bomb for whoever injects it. 20 is the same
#: order of magnitude as ``MemoryBackend.list_recent``'s default window, so a
#: digest roughly corresponds to "the newest page of memory".
_DIGEST_MAX_FACTS = 20

#: First line of every digest text. Stable on purpose (see the module docstring):
#: it carries no timestamp, no host name and no cache id, so the text of a
#: digest changes if and only if the underlying memory changed.
_DIGEST_HEADER = "# memory digest"

#: Body line used when a scope is healthy but remembers nothing. Without it the
#: empty digest would be an empty string -- exactly what a *failed* digest
#: returns -- and a caller could not tell "answered, nothing there" from "the
#: engine never answered" without inspecting ``MemoryDigest.degraded`` (F9).
_DIGEST_EMPTY_SENTINEL = "(no facts remembered)"


#: A canonical UUID anywhere in a digest body (#2261). Honcho's deriver renders
#: peer ids of the form ``<tenant-uuid>_<workspace-uuid>`` straight into its
#: prose; a digest is prompt-ready context for humans and agents, so a raw UUID
#: is noise (and leaks internal identifiers the caller never asked for).
_UUID_PATTERN = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)

#: The peer-id shape the engine writes: two UUIDs joined by ``_``. Matched first
#: so the pair can be replaced by ONE readable label instead of leaving a
#: dangling separator.
_PEER_ID_PATTERN = re.compile(
    r"(?P<first>[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
    r"_"
    r"(?P<second>[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)

#: Reverse relation on ``Artifact`` -> candidate readable fields, checked in
#: order. A missing reverse object raises ``RelatedObjectDoesNotExist`` (an
#: ``AttributeError`` subclass), which ``getattr(..., None)`` swallows.
_ARTIFACT_LABEL_RELATIONS: tuple[str, ...] = (
    "requirement",
    "stakeholder_need",
    "architecture_element",
    "test_case",
    "adr",
    "risk",
    "issue",
    "document",
    "work_item",
    "goal",
)


@dataclass
class MemoryEntryRef:
    """Backend-agnostic view of a persisted memory entry.

    ``entry_id`` is ALWAYS ReqogniLoom's own UUID for a locally-canonical row;
    a raw external id only appears here when a similarity query found an
    external object with no local mirror (then ``distance`` is ``None`` and
    ``backend_ref`` is unset).

    ``distance`` is the backend's similarity metric to whatever query produced
    this ref (e.g. cosine distance for :meth:`MemoryBackend.query`; lower =
    more similar), or ``None`` when the ref was not produced by a similarity
    query (``write``/``upsert``/``list_recent``/``list_entries``/``delete``) or
    the backend could not compute one. Every extra field is optional and
    defaulted so existing callers/tests that construct a ``MemoryEntryRef``
    positionally keep working.
    """

    entry_id: MemoryEntryId
    content: str
    confidence: float = 1.0
    distance: float | None = None
    scope: str | None = None
    backend_ref: str | None = None
    contributor_user_id: UUID | None = None
    created_at: datetime | None = None
    superseded_by: str | None = None
    #: Relevance of this ref to the query that produced it, normalised to
    #: ``[0, 1]`` (higher = closer), or ``None`` when not produced by a
    #: similarity query / the backend could not compute one (#2261). Distinct
    #: from ``distance`` on purpose: Honcho refuses to publish a distance for a
    #: foreign conclusion (memory.tasks' supersede branch keys off it), yet the
    #: search surface still needs a real relevance signal to apply a floor.
    score: float | None = None
    #: #2736: Honcho conclusion level (``explicit``/``deductive``/``inductive``/
    #: ``contradiction``) or ``derived_message`` for message-level recall.
    #: ``None`` for backends that do not classify facts.
    level: str | None = None


def _score_from_distance(distance: float | None) -> float | None:
    """Map cosine distance (lower = closer) to a ``[0, 1]`` relevance score.

    ``1 - distance`` is cosine similarity; values outside the cosine range are
    clamped so a numerical outlier can never produce a score a caller would
    read as "more than perfect". ``None`` stays ``None`` (unknown ≠ zero).
    """
    if distance is None:
        return None
    try:
        return max(0.0, min(1.0, 1.0 - float(distance)))
    except (TypeError, ValueError):
        return None


@dataclass
class MemoryHealth:
    """Structured health result for a memory backend (RFC #1002).

    ``degraded`` is ``True`` whenever the backend is answering but cannot do
    its full job (e.g. the embedding endpoint is unconfigured) -- callers that
    only care about ``ok`` can ignore it, callers that render a dashboard can
    distinguish "down" from "up but degraded".
    """

    ok: bool
    backend: str
    detail: str
    degraded: bool = False


@dataclass(frozen=True)
class MemoryScopeStats:
    """Backend-neutral admin stats for ONE memory scope (#2728).

    This is the contract the System-Admin memory overview uses instead of
    querying the ``MemoryEntry`` mirror directly: every numeric/timestamp
    field comes from the ACTIVE backend through :meth:`MemoryBackend.
    scope_stats`, and :attr:`source` / :attr:`mirror_derived` say whether the
    numbers are engine-native (``engine``), read from the local canonical
    table (``store``) or from a local mirror of an external engine
    (``mirror``). A backend that cannot answer returns ``None`` from
    ``scope_stats`` and the service applies its explicit ORM fallback.

    ``count`` is the live (non-superseded) entry count and MUST agree with
    :meth:`MemoryBackend.count` for the same scope (the conformance suite
    pins this). ``contributor_ids`` is the de-duplicated set of
    ``contributor_user_id`` values (``None`` contributors excluded); it is a
    tuple so the value object stays frozen/hashable. ``last_activity_at`` is
    the newest live row's ``created_at`` or ``None`` for an empty scope.
    """

    scope: str
    scope_id: UUID
    count: int | None = None
    last_activity_at: datetime | None = None
    contributor_ids: tuple[UUID, ...] = ()
    source: str = "unavailable"
    mirror_derived: bool = False
    degraded: bool = False
    detail: str = ""


@dataclass(frozen=True)
class MemoryDerivationSLO:
    """Backend-neutral derivation/consolidation SLO snapshot (#2732).

    Every field except the provenance flags is OPTIONAL: a backend that does
    not expose a signal reports ``None`` / ``unsupported`` / ``unknown`` --
    never a fabricated zero (the F9 "down is not empty" discipline applied to
    the Deriver queue). The vocabulary for :attr:`derivation_status` is
    :data:`VALID_DERIVATION_STATUSES`; for :attr:`queue_status` it is
    :data:`VALID_QUEUE_SLO_STATUSES`.

    ``queue_depth`` is the current backlog (``pending + in_progress`` when the
    backend exposes both); ``queue_processed`` / ``queue_errored`` are the
    engine's cumulative work-unit counters and ``queue_error_rate`` is
    ``errored / processed`` in ``[0, 1]``. ``thresholds`` publishes the alert
    policy that produced ``breaches``; breach values are tri-state -- ``True``
    breached, ``False`` within threshold, ``None`` not evaluable (unsupported
    or unknown signal) -- so a dashboard can distinguish "green" from "cannot
    tell".
    """

    supported: bool = False
    source: str = "unsupported"
    backend: str = ""
    derivation_status: str = "unsupported"
    queue_status: str = "unsupported"
    last_success_at: datetime | None = None
    last_error_at: datetime | None = None
    last_error: str | None = None
    last_error_class: str | None = None
    queue_error_rate: float | None = None
    queue_depth: int | None = None
    queue_processed: int | None = None
    queue_errored: int | None = None
    queue_pending: int | None = None
    queue_in_progress: int | None = None
    queue_total: int | None = None
    queue_completed: int | None = None
    thresholds: dict[str, float] = field(default_factory=dict)
    breaches: dict[str, bool | None] = field(default_factory=dict)
    detail: str = ""


def default_slo_thresholds() -> dict[str, float]:
    """Return a fresh copy of the published SLO alert thresholds (#2732)."""
    return {
        "queue_error_rate": DEFAULT_SLO_QUEUE_ERROR_RATE_THRESHOLD,
        "queue_depth": DEFAULT_SLO_QUEUE_DEPTH_THRESHOLD,
    }


def evaluate_slo_breaches(
    *,
    derivation_status: str,
    queue_error_rate: float | None,
    queue_depth: int | None,
    thresholds: dict[str, float] | None = None,
) -> dict[str, bool | None]:
    """Evaluate the tri-state breach flags for an SLO snapshot (#2732).

    ``derivation_failed`` is ``True`` only for the explicit ``failed`` status,
    ``False`` for ``ok``/``none`` and ``None`` for ``unknown``/``unsupported``
    (absence of a failure signal on an unobservable surface is not proof of
    health). Rate/depth breaches are ``None`` whenever their input signal is
    missing, so an unsupported backend never reads "green".
    """
    limits = thresholds or default_slo_thresholds()
    rate_limit = float(
        limits.get("queue_error_rate", DEFAULT_SLO_QUEUE_ERROR_RATE_THRESHOLD)
    )
    depth_limit = float(limits.get("queue_depth", DEFAULT_SLO_QUEUE_DEPTH_THRESHOLD))

    if derivation_status == "failed":
        derivation_breach: bool | None = True
    elif derivation_status in ("ok", "none"):
        derivation_breach = False
    else:  # unknown / unsupported / any rogue value
        derivation_breach = None

    rate_breach = (
        None if queue_error_rate is None else bool(queue_error_rate > rate_limit)
    )
    depth_breach = None if queue_depth is None else bool(queue_depth > depth_limit)
    return {
        "derivation_failed": derivation_breach,
        "queue_error_rate": rate_breach,
        "queue_depth": depth_breach,
    }


def build_derivation_slo(
    *,
    supported: bool,
    source: str,
    derivation_status: str,
    queue_status: str,
    backend: str = "",
    thresholds: dict[str, float] | None = None,
    last_success_at: datetime | None = None,
    last_error_at: datetime | None = None,
    last_error: str | None = None,
    last_error_class: str | None = None,
    queue_error_rate: float | None = None,
    queue_depth: int | None = None,
    queue_processed: int | None = None,
    queue_errored: int | None = None,
    queue_pending: int | None = None,
    queue_in_progress: int | None = None,
    queue_total: int | None = None,
    queue_completed: int | None = None,
    detail: str = "",
) -> MemoryDerivationSLO:
    """Construct an :class:`MemoryDerivationSLO` with normalised vocabularies
    and consistently evaluated breach flags.

    Backends MUST build their snapshot through this helper so the published
    status vocabularies and the threshold evaluation cannot drift between
    adapters. Rogue status values normalise to ``unknown``.
    """
    limits = thresholds or default_slo_thresholds()
    if derivation_status not in VALID_DERIVATION_STATUSES:
        derivation_status = "unknown"
    if queue_status not in VALID_QUEUE_SLO_STATUSES:
        queue_status = "unknown"
    # A rate is a ratio in [0, 1]; clamp a mis-parsed engine value instead of
    # publishing an impossible percentage.
    if queue_error_rate is not None:
        try:
            queue_error_rate = max(0.0, min(1.0, float(queue_error_rate)))
        except (TypeError, ValueError):
            queue_error_rate = None
    breaches = evaluate_slo_breaches(
        derivation_status=derivation_status,
        queue_error_rate=queue_error_rate,
        queue_depth=queue_depth,
        thresholds=limits,
    )
    return MemoryDerivationSLO(
        supported=supported,
        source=source,
        backend=backend,
        derivation_status=derivation_status,
        queue_status=queue_status,
        last_success_at=last_success_at,
        last_error_at=last_error_at,
        last_error=last_error,
        last_error_class=last_error_class,
        queue_error_rate=queue_error_rate,
        queue_depth=queue_depth,
        queue_processed=queue_processed,
        queue_errored=queue_errored,
        queue_pending=queue_pending,
        queue_in_progress=queue_in_progress,
        queue_total=queue_total,
        queue_completed=queue_completed,
        thresholds=limits,
        breaches=breaches,
        detail=detail,
    )


def unsupported_derivation_slo(
    *, derivation_status: str = "unsupported", backend: str = ""
) -> MemoryDerivationSLO:
    """The honest default for a backend with no derivation/queue SLO surface."""
    return build_derivation_slo(
        supported=False,
        source="unsupported",
        backend=backend,
        derivation_status=derivation_status
        if derivation_status in VALID_DERIVATION_STATUSES
        else "unknown",
        queue_status="unsupported",
        detail="backend exposes no derivation queue/SLO surface",
    )


class MemoryBackendUnavailableError(RuntimeError):
    """The active memory backend could not reach its engine (issue #1823).

    Raised when a WRITE cannot be persisted because the external engine (e.g.
    Honcho) is unreachable, answers 5xx, or times out. Before this type the
    raw SDK/transport exception (`honcho.http.exceptions.ServerError`,
    `httpx.ConnectError`, ...) escaped the service and both transports answered
    a generic **500** -- indistinguishable from a defect, and impossible for a
    client to retry intelligently.

    Mirrors the marker-exception pattern of :mod:`application.base`: a plain
    type carrying a stable ``error_code`` plus the bounded ``detail`` the
    transport should publish. Mapping:

    * REST (``memory.memory_rest._memory_error_response``): **503** with
      ``SERVICE_UNAVAILABLE`` and a body that carries the same
      ``backend``/``ok``/``detail``/``degraded`` envelope the read path uses;
    * MCP (``mcp_server.tools.base.map_tool_exception``): the tool-execution
      error ``SERVICE_UNAVAILABLE`` with the same message.

    ``detail`` is built by the backend from the failing exception (type name +
    a bounded message) so it never carries memory content -- see
    ``memory.honcho_backend._engine_unavailable_detail``.
    """

    #: Stable transport code, shared by REST and MCP (see the docstring).
    error_code = "SERVICE_UNAVAILABLE"

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class WebhookRejected(Exception):
    """A provider webhook delivery was refused.

    The generic receiver (``memory.memory_rest.MemoryProviderWebhookView``)
    turns this into the HTTP answer; a backend's ``verify_webhook`` raises it
    after checking the provider's signature/enablement. Keeping the decision in
    the adapter lets each provider own its credential while the transport, body
    size guard, throttle and cache invalidation stay shared.

    Args:
        status: HTTP status the receiver must answer (e.g. 401, 503).
        code: Stable error code for the JSON envelope.
        message: Constant, non-disclosing message.
    """

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass
class MemoryDigest:
    """Prompt-ready digest of one scope's memory (RFC #1002 F6, Phase 3).

    A digest answers "what does this scope remember right now?" in one bounded
    string, so a consumer can load context without paging ``list_entries``
    (which needs N round trips, a token budget per page and a merge step on the
    caller's side -- and which on Honcho bypasses the engine's own peer
    representation, the artefact this class exists to expose).

    ``text`` is the digest body. Both shipped backends render it
    deterministically: identical state produces byte-identical ``text``, so a
    digest can be cached, diffed or asserted on. It deliberately carries no
    timestamp -- ``generated_at`` holds that separately, and a clock inside the
    text would make every digest differ from every other one.

    ``generated_at`` is when the digest was produced; ``backend`` names the
    engine that produced it (``pgvector``/``honcho``/...), so a caller can tell
    which one answered even though the response envelope's ``backend`` key comes
    from the (cached) health probe.

    ``degraded`` is the one field a caller MUST inspect before trusting
    ``text`` -- it follows :class:`MemoryHealth`'s rule. ``False`` means the
    backend answered and ``text`` is a faithful picture of that scope,
    *including* the empty case: "this scope remembers nothing" is a valid answer
    and F9 requires it to stay distinguishable from an outage. ``True`` means
    the backend could not do its job (unreachable engine, unreadable table,
    unknown scope); ``text`` is then empty or a best-effort rendering from a
    local fallback. :meth:`MemoryBackend.digest` never raises -- a failing
    backend always degrades into this flag instead.

    ``derivation_status`` + ``derived_count`` (AP-B5.1, #1155) answer a
    question ``degraded`` deliberately does NOT cover: whether the engine has
    *derived* anything for this scope. A backend can be perfectly healthy
    (``degraded=False``) while its deriver never ran -- that is the exact
    #1155 beta.18 state, and it must not masquerade as "healthy memory".
    ``derivation_status`` is one of :data:`VALID_DERIVATION_STATUSES`;
    ``derived_count`` is the number of derived conclusions when the backend
    can bound it EXACTLY within its probe budget, else ``None`` -- a floor is
    not a total and is never reported as one (F9: no invented counts). The
    defaults (``unknown``/``None``) keep a backend that has not implemented
    the probe honest instead of letting it claim ``ok``.
    """

    text: str
    generated_at: datetime
    backend: str
    degraded: bool = False
    derivation_status: str = "unknown"
    derived_count: int | None = None


@dataclass
class MemoryAnswer:
    """Natural-language answer to a question against one scope's memory.

    Where :class:`MemoryDigest` answers "what does this scope remember right
    now?" by rendering facts, an answer answers a *caller's actual question*
    ("what did the team decide about auth?") using a backend's generative
    dialectic surface. On Honcho that is ``peer.chat()``: the engine reasons
    over the peer representation (and, when a session is given, the
    observations recorded in it) instead of returning a raw fact dump.

    The field contract is deliberately identical to :class:`MemoryDigest` so a
    caller that already handles a digest handles an answer without a second
    code path:

    * ``text`` is the answer body. Unlike a digest it is ENGINE-GENERATED, so
      it is not guaranteed to be byte-deterministic for identical state -- only
      a dialectic backend can produce it at all.
    * ``generated_at`` is when the answer was produced; ``backend`` names the
      engine that produced it (``pgvector``/``honcho``/...).
    * ``degraded`` is the field a caller MUST inspect before trusting ``text``
      -- it follows :class:`MemoryHealth`'s rule. ``False`` means the backend
      answered; ``True`` means it could not (no dialectic surface on this
      backend, unreachable engine, unknown scope) and ``text`` is empty or a
      best-effort rendering. :meth:`MemoryBackend.ask` never raises -- a
      failing backend always degrades into this flag instead, exactly like
      :meth:`MemoryBackend.digest`.
    * ``detail`` is an optional, non-user-data diagnosis. On a degraded answer
      it follows the ``engine_error:<ExceptionClassName>`` /
      ``unknown_scope:<ExceptionClassName>`` convention, so "the engine is down"
      is distinguishable from "you asked for a scope that does not exist"
      without the caller having to parse logs; the exception class name stays a
      substring of ``detail``, so a consumer that matched the old bare class
      name keeps matching. On a successful but empty answer a dialectic backend
      may set the positive hint ``no_relevant_memory`` (F9: ``degraded`` stays
      ``False`` -- "nothing relevant known" is an answer, not an outage).
      Otherwise empty; never carries memory content.
    """

    text: str
    generated_at: datetime
    backend: str
    degraded: bool = False
    detail: str = ""


@dataclass(frozen=True)
class ConsolidationResult:
    """Outcome of one :meth:`MemoryBackend.consolidate` request (T-A4-2).

    ``consolidate`` asks a backend to run one *consolidation pass* -- on Honcho
    that is the engine's own "dream", the periodic re-derivation of a peer's
    representation. Like the rest of the backend port it is a capability, not a
    guarantee: ``status`` is one of :data:`VALID_CONSOLIDATION_STATUSES`, so a
    caller can tell "the engine took the request" (``scheduled``) apart from
    "this store has no such surface, nothing was attempted" (``unsupported``)
    and from "the request failed" (``failed``).

    ``scheduled`` deliberately says nothing about the result: the dream itself
    runs asynchronously inside the engine, so its effect is only observable
    through :meth:`MemoryBackend.digest` later on (the 7-day quality
    measurement of T-A4-2 is a deployment-bound observation, not something
    this call can assert).

    ``detail`` is a non-user-data diagnosis (the peer id, or a
    ``"<prefix>:<ExceptionClassName>"`` token following :class:`MemoryAnswer`'s
    convention). It never carries memory content.
    """

    status: ConsolidationStatus
    detail: str = ""


@dataclass(frozen=True)
class SessionSummary:
    """One engine-generated summary of a single session (Plan A T-A4-5).

    A backend with a session surface (Honcho) may keep a short and a long
    summary per session; the engine produces them asynchronously, so
    "not there yet" is a clean empty answer rather than a failure.

    ``created_at`` is the engine's own timestamp, normalised to a
    ``datetime`` when readable and ``None`` otherwise -- the REST/MCP
    contract orders by it, and a summary without a readable timestamp sorts
    last instead of being dropped.
    """

    kind: SessionSummaryKind
    text: str
    created_at: datetime | None = None


@dataclass(frozen=True)
class MemoryCapabilities:
    """What a backend can really do (Plan A T-A0b-1, #1316).

    Declared per backend as a class-level constant so callers can answer
    capability questions without invoking (or probing) the backend. The
    defaults describe the safest useful backend: retrieval without a
    generative surface. ``max_query_chars`` / ``max_ask_query_chars`` are the
    backend's own request bounds; the services read them instead of carrying
    literals (T-A0b-2).
    """

    dialectic: bool = False
    search: bool = True
    search_derived: bool = False
    consolidation: bool = False
    scopes: tuple[str, ...] = VALID_MEMORY_SCOPES
    summaries: bool = False
    webhooks: bool = False
    #: True when rows are mirrored to an external store (Honcho, Qdrant) rather
    #: than living only in this database (pgvector). The reconcile command uses
    #: it for severity and to decide whether an external scan is meaningful.
    external_store: bool = False
    #: #2728: the backend implements the System-Admin stats contract
    #: (:meth:`MemoryBackend.scope_stats` and
    #: :meth:`MemoryBackend.list_scope_owners`). When ``False`` the admin
    #: service falls back to direct ORM aggregates and labels the result
    #: mirror/store-derived rather than backend-answered.
    admin_stats: bool = False
    #: #2732: the backend can answer a tenant-scoped derivation/queue SLO
    #: snapshot through :meth:`MemoryBackend.derivation_slo`. When ``False``
    #: the SLO block is explicitly unsupported (null/unknown values), never a
    #: fabricated zero.
    derivation_slo: bool = False
    max_query_chars: int = 2000
    max_ask_query_chars: int = 10000


@dataclass(frozen=True)
class BackendSettingField:
    """One backend setting the admin surface may persist (T-A0b-3).

    ``type`` is the renderer/validator contract (``str``, ``int``, ``float``,
    ``bool``, ``choice``, ``secret``). ``secret`` fields are NEVER read from or
    written to ``backend_options``; they travel in the encrypted blob and are
    only reported as ``secrets_set``.
    """

    name: str
    type: str
    env_var: str | None = None
    default: Any = None
    choices: tuple[str, ...] = ()
    min_value: float | None = None
    max_length: int | None = None
    label_key: str = ""


def _coerce_setting(field: BackendSettingField, raw: str) -> Any:
    """Coerce an environment string to the field's declared type."""
    if field.type == "int":
        return int(raw)
    if field.type == "float":
        return float(raw)
    if field.type == "bool":
        return str(raw).strip().lower() in {"1", "true", "yes", "on"}
    return raw


class MemoryBackend(ABC):
    """Provider-agnostic read/write facade for consolidated memory facts."""

    #: Declared capability contract. Every concrete backend overrides this.
    capabilities: ClassVar[MemoryCapabilities] = MemoryCapabilities()

    #: Registry key this backend's settings live under in
    #: ``SystemMemorySettings.backend_options`` (``""`` = no settings).
    settings_key: ClassVar[str] = ""

    #: Declared settings schema rendered by the admin surface.
    settings_schema: ClassVar[tuple[BackendSettingField, ...]] = ()

    @classmethod
    def effective_settings(cls) -> dict[str, Any]:
        """Resolve ``DB override > env > default`` for the non-secret fields.

        Secrets are deliberately excluded: their values are never returned by
        any read surface. Use :meth:`secret_names` to report ``secrets_set``.
        """
        override: dict[str, Any] = {}
        try:
            from memory.models import SystemMemorySettings

            row = SystemMemorySettings.objects.first()
            if row is not None:
                override = (row.backend_options or {}).get(cls.settings_key, {}) or {}
        except Exception:  # noqa: BLE001 - settings must never break a read
            override = {}

        values: dict[str, Any] = {}
        for setting in cls.settings_schema:
            if setting.type == "secret":
                continue
            if setting.name in override and override[setting.name] is not None:
                values[setting.name] = override[setting.name]
                continue
            raw = os.environ.get(setting.env_var) if setting.env_var else None
            values[setting.name] = (
                _coerce_setting(setting, raw) if raw not in (None, "") else setting.default
            )
        return values

    @classmethod
    def secret_names(cls) -> tuple[str, ...]:
        """Names of the declared ``secret`` fields (never their values)."""
        return tuple(
            setting.name for setting in cls.settings_schema if setting.type == "secret"
        )

    @property
    def ask_available(self) -> bool:
        """Whether :meth:`ask` can answer for real.

        Back-compat accessor for the former class attribute: it now derives
        from :attr:`capabilities` so the declaration and the advertised flag
        can never disagree.
        """
        return self.capabilities.dialectic

    #: Scope-less derivation status advertised on the health envelope
    #: (``memory.health.envelope()``, AP-B5.1 #1155). This is deliberately NOT
    #: the per-scope truth -- the health surface has no scope to probe -- only
    #: the capability answer: a backend with no deriver at all (``pgvector``)
    #: overrides this to ``unsupported``; a backend that CAN derive but whose
    #: per-scope status travels on the digest (:class:`MemoryDigest.
    #: derivation_status`) keeps the ``unknown`` default, which the envelope
    #: reads as "derivation possible here, not probed on this surface". Must
    #: be one of :data:`VALID_DERIVATION_STATUSES`; anything else is
    #: normalised to ``unknown`` by the health probe.
    derivation_status: str = "unknown"

    #: Provenance label for ADMIN reads that page the LOCAL ``MemoryEntry``
    #: table (the admin entries list / PCA projection), as opposed to the
    #: per-scope :class:`MemoryScopeStats.source`. ``"store"`` means the local
    #: table is this backend's canonical store (pgvector/qdrant); an external
    #: engine whose local rows are only a mirror (Honcho) overrides this to
    #: ``"mirror"`` so the admin surface can label the read as mirror-derived
    #: and not engine-complete.
    admin_read_source: ClassVar[str] = "store"

    # -- optional provider extension points (default no-op) ----------------
    #
    # A provider that needs inbound events or external tenant lifecycle can
    # override these without touching the core: the registry, the settings
    # schema, the capability flags and the conformance suite already treat a
    # backend as a plugin. They are intentionally non-abstract so an existing
    # adapter stays valid.

    def webhook_route(self) -> str | None:
        """Path segment for inbound provider events, or None (no webhook).

        A backend that returns a value declares an endpoint under
        ``/api/v1/memory/webhooks/<segment>/``; :meth:`verify_webhook` owns
        the authentication and payload parsing for it.
        """
        return None

    def verify_webhook(self, request: Any) -> list[dict[str, Any]] | None:
        """Authenticate and decode one inbound webhook request.

        Returns the recognised events (opaque dicts) or None when the backend
        does not consume webhooks. Implementations must raise on an invalid
        signature/payload; the caller maps that to 400/401. Default: none.
        """
        return None

    def provision_tenant(self, tenant_id: UUID) -> None:
        """Create any external tenant state on first use. Default: no-op."""

    def teardown_tenant(self, tenant_id: UUID) -> None:
        """Remove external tenant state on tenant deletion. Default: no-op."""

    def reconcile_external(
        self,
        tenant_ids: list[UUID],
        workspace_id: UUID | None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Return ``(orphans, scan_findings)`` from the external store.

        A backend that mirrors rows elsewhere overrides this; the reconcile
        command calls it for every backend instead of branching on its name.
        The default (no external store) reports nothing.
        """
        return [], []

    # -- canonical-store API (RFC #1002) ---------------------------------

    @abstractmethod
    def write(
        self,
        tenant_id: UUID,
        scope: str,
        scope_id: UUID,
        content: str,
        *,
        contributor_user_id: UUID | None = None,
        source_event_id: UUID | None = None,
        source_session_id: UUID | None = None,
        language: str = "",
        confidence: float = 1.0,
        entity_type: str = "",
        backend_ref: str | None = None,
    ) -> MemoryEntryRef:
        """Persist ``content`` as a new memory entry for ``scope``/``scope_id``.

        Returns a ref whose ``entry_id`` is ReqogniLoom's own UUID primary key,
        never the external backend's id (that travels in ``backend_ref``).
        """
        ...

    @abstractmethod
    def list_entries(
        self,
        tenant_id: UUID,
        scope: str,
        scope_id: UUID,
        *,
        limit: int = 25,
        offset: int = 0,
        q: str | None = None,
    ) -> tuple[list[MemoryEntryRef], int]:
        """Return ``(page, total)`` of live entries, newest first.

        ``total`` is the count of ALL live entries matching ``q`` (not just the
        returned page); ``q`` is a case-insensitive substring filter on
        ``content``. Live = not superseded by a newer entry.
        """
        ...

    @abstractmethod
    def count(self, tenant_id: UUID, scope: str, scope_id: UUID) -> int:
        """Return the number of live entries for ``scope``/``scope_id``."""
        ...

    @abstractmethod
    def delete_entry(self, tenant_id: UUID, entry_id: MemoryEntryId) -> bool:
        """Delete one entry, returning whether a local row was removed.

        ``entry_id`` may be our UUID or, defensively, a raw external id (looked
        up via ``backend_ref``).
        """
        ...

    @abstractmethod
    def delete_scope(self, tenant_id: UUID, scope: str, scope_id: UUID) -> int:
        """Delete every entry for ``scope``/``scope_id``; return rows removed."""
        ...

    @abstractmethod
    def health(self) -> MemoryHealth:
        """Return a structured health result; never raises."""
        ...

    @abstractmethod
    def digest(self, tenant_id: UUID, scope: str, scope_id: UUID) -> MemoryDigest:
        """Return a bounded, prompt-ready digest of ``scope``'s live memory.

        Consumers call this instead of assembling a summary from
        ``list_entries``: it is one call, bounded by the backend's own fact cap
        (:data:`_DIGEST_MAX_FACTS`), and -- on Honcho -- it surfaces the engine's
        *derived* artefact (peer representation / peer card) rather than a raw
        fact dump.

        Contract, identical for every backend:

        * never raises. Any failure (unreachable engine, unreadable table,
          unknown scope) returns a :class:`MemoryDigest` with ``degraded=True``
          and an empty or best-effort ``text``;
        * an EMPTY but healthy scope is NOT degraded (F9): it returns
          ``degraded=False``, because "nothing is remembered" must stay
          distinguishable from "the backend is down";
        * ``text`` is deterministic for identical state (see
          :class:`MemoryDigest`);
        * ``derivation_status`` is filled from the backend's real derivation
          signal (AP-B5.1, #1155): ``unsupported`` where no deriver exists,
          the probed state where one does, ``unknown`` where the probe could
          not determine -- never a optimistic default (see
          :class:`MemoryDigest`).
        """
        ...

    @abstractmethod
    def ask(
        self,
        tenant_id: UUID,
        scope: str,
        scope_id: UUID,
        query: str,
        *,
        reasoning_level: str | None = None,
    ) -> MemoryAnswer:
        """Answer ``query`` from ``scope``'s memory in natural language.

        The read-side counterpart of :meth:`query` that uses a backend's
        *generative* surface instead of returning matching entries: on Honcho,
        ``peer.chat(query, session=<scope session>, reasoning_level=...)``
        reasons over the peer representation (scoped to the scope's session)
        rather than echoing facts. A backend without a dialectic engine degrades
        (see below).

        ``reasoning_level`` (``None`` = backend default) selects how much
        reasoning the engine spends; it must be one of
        :data:`VALID_REASONING_LEVELS` when given.

        Contract, identical for every backend:

        * never raises. Any failure -- unreachable engine, unknown scope, a
          backend with no dialectic surface -- returns a :class:`MemoryAnswer`
          with ``degraded=True`` and an empty or best-effort ``text``;
        * a backend that cannot answer at all (e.g. pgvector, which has no LLM)
          returns ``degraded=True`` rather than pretending an empty answer is a
          real one -- "cannot ask here" must stay distinguishable from "asked,
          nothing known" (F9).
        """
        ...

    def ask_timeout_seconds(self) -> float | None:
        """Return the request timeout :meth:`ask` runs under, or None.

        Issue #2333: the latency audit of an ask records this value as
        ``timeout_s``. ``None`` means the backend declares no bounded ask
        timeout -- and it is recorded as null, never replaced by a made-up
        number (120 for Honcho, 60 for the LLM sync budget, ...). A backend
        that talks to an external generative engine overrides this with the
        real timeout it configured on that client.
        """
        return None

    # -- optional capabilities (concrete defaults degrade honestly) ------

    def consolidate(
        self, tenant_id: UUID, scope: str, scope_id: UUID
    ) -> ConsolidationResult:
        """Request one consolidation ("dream") pass for ``scope``/``scope_id``.

        Optional, capability-gated surface (Plan A T-A4-2): on an engine that
        derives its own representations (Honcho) this schedules the periodic
        dream for the scope's peer; on a plain store it is a no-op.

        Contract, identical for every backend:

        * never raises -- a backend that fails reports ``failed`` (see
          :class:`ConsolidationResult`);
        * this default implementation answers ``unsupported`` and does NOT
          touch the engine, which is what every backend whose
          ``capabilities.consolidation`` is ``False`` (``pgvector``,
          ``qdrant``) gets without an override: "this store cannot consolidate"
          must stay distinguishable from "consolidation failed", and an
          unsupported call must cost nothing;
        * a backend that CAN consolidate answers ``scheduled`` once the engine
          accepted the request -- the work itself is asynchronous on the engine
          side.

        The arguments are accepted but unused here on purpose, so the
        signature stays identical on the backends that can act on them.
        """
        return ConsolidationResult(
            status="unsupported",
            detail=f"{type(self).__name__} has no consolidation surface",
        )

    def session_ref_for_scope(
        self, tenant_id: UUID, scope: str, scope_id: UUID
    ) -> str | None:
        """Return this backend's stable session reference for a scope.

        Optional companion of :meth:`session_summaries` (Plan A T-A4-5): a
        backend that models memory as sessions can answer "which session
        belongs to ``(scope, scope_id)``"; a plain store cannot, and answers
        ``None``. The service uses the answer to decide whether a caller-named
        session belongs to the workspace's peer or to the caller's own user
        peer BEFORE reading anything (QR-S04, see
        :meth:`MemoryEntryService.session_summaries`).

        The reference must be tenant-namespaced by construction, like every
        other id this port derives (see the module docstring) -- the service
        never treats it as a secret, only as an identity to compare against.
        """
        return None

    def session_summaries(
        self, tenant_id: UUID, session_ref: str
    ) -> list[SessionSummary]:
        """Return the engine's summaries of ONE session (Plan A T-A4-5).

        Optional, capability-gated surface: a backend whose
        :attr:`MemoryCapabilities.summaries` is ``False`` (``pgvector``,
        ``qdrant``) returns an empty list and never touches the engine --
        "this store has no summaries" stays distinguishable from "the session
        has no summaries yet" through the capability flag the service reads.

        Isolation is the caller's obligation (QR-S04): this method must only
        ever address ``session_ref`` itself, never a workspace-wide read, and
        the service has already established that the reference belongs to an
        authorised scope. Engine/transport errors propagate exactly like
        :meth:`query`'s, so the service can report
        ``degraded=True, detail="engine_error:<Class>"`` instead of pretending
        the session is empty (F9).
        """
        return []

    # -- admin stats / owner discovery (#2728) ---------------------------

    def scope_stats(
        self, tenant_id: UUID, scope: str, scope_id: UUID
    ) -> MemoryScopeStats | None:
        """Return backend-neutral admin stats for ONE scope, or ``None``.

        Optional, capability-gated surface (:attr:`MemoryCapabilities.
        admin_stats`). The default answers ``None`` -- "this backend does not
        implement the stats contract" -- and the admin service then applies
        its explicit ORM fallback instead of assuming zeros. A concrete
        backend SHOULD return stats whose ``count`` equals
        :meth:`count` for the same scope (the conformance suite pins this) and
        MUST label :attr:`MemoryScopeStats.source` honestly
        (``store``/``mirror``/``engine``). Implementations must not raise on a
        healthy scope; an unreachable store is reported via the returned
        object's ``degraded=True``/``detail`` when the backend can still
        construct the answer, or by ``None`` when it cannot.
        """
        return None

    def list_scope_owners(self, tenant_id: UUID, scope: str) -> list[UUID]:
        """Return the distinct owner ids that have LIVE rows in *scope*.

        Companion of :meth:`scope_stats` used by admin overview/list merging to
        discover which workspace/user/artifact scopes actually carry memory
        without querying the ORM directly. Optional and capability-gated: the
        default returns an empty list, and a backend declaring
        ``admin_stats=True`` MUST override it (the conformance suite checks the
        owners it wrote). The returned ids are de-duplicated; order is not
        significant.
        """
        return []

    # -- derivation / queue SLO (#2732) -----------------------------------

    def derivation_slo(self, tenant_id: UUID | None = None) -> MemoryDerivationSLO:
        """Return the backend-neutral derivation/queue SLO snapshot.

        Optional, capability-gated surface (:attr:`MemoryCapabilities.
        derivation_slo`). The default answers an explicit ``unsupported``
        snapshot built from :attr:`derivation_status` -- never invented queue
        numbers. A backend with a real queue/deriver surface (Honcho) overrides
        this; when *tenant_id* is ``None`` it returns the scope-less capability
        snapshot (no tenant-scoped engine call is allowed on the
        unauthenticated health surface), and when given it returns the
        tenant-scoped best-effort metrics. Implementations never raise: an
        unreachable engine degrades into ``unknown`` fields plus a bounded
        ``detail``.
        """
        return unsupported_derivation_slo(
            derivation_status=getattr(self, "derivation_status", "unknown")
        )

    # -- legacy facade (delegates to the canonical-store API) ------------

    @abstractmethod
    def upsert(
        self,
        tenant_id: UUID,
        scope: str,
        scope_id: UUID,
        content: str,
        source_event_id: UUID | None = None,
    ) -> MemoryEntryRef:
        """Persist ``content`` as a new memory entry for ``scope``/``scope_id``."""
        ...

    @abstractmethod
    def query(
        self,
        tenant_id: UUID,
        scope: str,
        scope_id: UUID,
        query_text: str,
        top_k: int = 5,
        *,
        source: MemoryQuerySource = "facts",
    ) -> list[MemoryEntryRef]:
        """Return the ``top_k`` entries most semantically similar to ``query_text``.

        ``source`` (Plan A T-A4-3) selects WHAT is searched, and every backend
        must honour it literally:

        * ``facts`` (default, historical behaviour) -- the stored/derived
          *conclusions* of the scope. Must stay byte-identical to the
          pre-T-A4-3 result for the same state;
        * ``derived`` -- the backend's own message-level (raw messages) recall
          for the SAME scope. On Honcho that is ``peer.search`` (messages
          authored by the scope's peer), not Honcho's derived conclusions:
          "derived" names the *other* recall surface of the backend, never a
          fabricated conclusion list;
        * ``all`` -- the union of both, de-duplicated by ``entry_id``.

        A backend that cannot serve a non-``facts`` source
        (:attr:`MemoryCapabilities.search_derived` is ``False``) MUST return an
        empty list for ``derived``/``all`` -- it must never silently answer with
        ``facts`` under a different name. The service maps that empty answer to
        ``degraded=True, detail="unsupported"`` (see
        ``MemoryEntryService.search``).

        A ``derived`` search is peer-scoped: it may only read the peer that
        corresponds to THIS ``(scope, scope_id)`` pair, and must post-filter its
        results by that peer id (QR-S04) so a misbehaving engine can never leak
        a sibling peer's content into the caller's answer.
        """
        ...

    def query_source_supported(self, source: str) -> bool:
        """Whether this backend can answer ``source`` (Plan A T-A4-3).

        ``facts`` is always supported (it is the historical contract); every
        other source requires :attr:`MemoryCapabilities.search_derived`. Kept
        on the backend so the service and the backends cannot drift apart on
        which store really has a second recall surface.
        """
        if source == "facts":
            return True
        if source in ("derived", "all"):
            return bool(self.capabilities.search_derived)
        return False

    @abstractmethod
    def list_recent(
        self, tenant_id: UUID, scope: str, scope_id: UUID, limit: int = 20
    ) -> list[MemoryEntryRef]:
        """Return the ``limit`` most recently created entries, newest first."""
        ...

    @abstractmethod
    def forget(self, tenant_id: UUID, entry_id: MemoryEntryId) -> None:
        """Permanently delete the entry identified by ``entry_id``.

        ``entry_id`` must be an id this same backend issued (see
        :data:`MemoryEntryId`) — ids are not portable between backends.
        """
        ...

    @abstractmethod
    def health_check(self) -> tuple[bool, str]:
        """Return ``(is_healthy, detail_message)`` for this backend.

        A quick, bounded connectivity check — never raises; callers (the
        System Health dashboard) treat any exception as equivalent to
        ``(False, str(exc))``.
        """
        ...
