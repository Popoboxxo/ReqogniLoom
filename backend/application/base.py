"""
ApplicationService — ServiceBase and shared utilities.

leaf_id : ApplicationService Foundation
req_id  : REQ-L2-AS-018 (ACID), REQ-L2-AS-019 (Audit), REQ-L2-AS-021 (Auth),
          REQ-L2-AS-022 (Tenant), REQ-L2-AS-023 (Performance)

ServiceBase is the common ancestor for all CRUD-oriented domain services in
the ApplicationServiceSystem. Subclasses (ArtifactService, RequirementService,
…) inherit:

  - _assert_permission(ctx, required_role): RBAC gate
  - _set_tenant_context(ctx): thread-local propagation for ORM queries
  - _emit_event(event): writes a DomainEvent to the outbox in the current
    transaction (SA-02 — was previously deferred to an on_commit hook)
  - _audit(ctx, operation, entity_type, entity_id, **kw): synchronous AuditLog
    write inside the current transaction (MVP path; async path via event bus)

Extension pattern for Steps 2+3:
  1. Create e.g. backend/application/services_step2.py
  2. Define new service classes that inherit from ServiceBase.
  3. Import them in backend/application/services.py (the thin re-export facade)
     without modifying the existing imports:

       # services.py (unchanged existing imports stay)
       from application.services_step2 import NewService
       __all__ += ["NewService"]

  Do NOT modify ServiceBase or any file in this module for new services.

Reference:
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/
    L2_ApplicationServiceSystem_Architecture.md  (ADR-AS-01)
"""
from __future__ import annotations

import logging
from uuid import UUID

from django.db.models import Q

from application.event_bus import DomainEvent, get_event_bus
from auth_tenancy.context import AuthContext
from llm_adapter.errors import (
    LLM_CAPABILITY_DISABLED,
    LLM_NOT_CONFIGURED,
    LlmCapabilityDisabledError,
    LlmNotConfiguredError,
)
from persistence.errors import NotFoundError, PermissionDeniedError, ValidationError
from persistence.tenancy import TenantContext

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Domain exceptions
#
# PermissionDeniedError, NotFoundError and ValidationError now live in
# persistence/errors.py (Layer 0) — re-exported here unchanged so every
# existing `from application.base import NotFoundError` (etc.) keeps working.
# See persistence/errors.py's module docstring for why (SYSTEMAUDIT_2026-08-27
# P1-12).
# ---------------------------------------------------------------------------


class BaselineGateBlockedError(ValidationError):
    """Raised when the SE-Auditor gate refuses a baseline build (GH-513).

    A ``ValidationError`` subclass so every existing ``except ValidationError``
    caller (REST views, MCP tools, ChangeRequestService) keeps behaving exactly
    as before, but a *distinct* type so the API layer can answer a dedicated
    error code. That code is what lets a client tell the two dead ends apart:

      * this one — known BLOCKER findings, resolvable either by fixing them or
        by re-sending the request with a documented ``override_reason``;
      * a plain ``ValidationError`` from the same gate — the auditor itself
        could not be evaluated (GH-400 fail-closed), which is *not* waivable.

    Note for the REST layer: ``_service_error_response`` maps exception types
    by exact identity, not ``isinstance`` — a new subclass MUST be registered
    in ``_EXC_TO_HTTP``/``_EXC_TO_CODE`` or it degrades to a 500.
    """


class WaiverReasonPolicyViolation(ValidationError):
    """Raised when a suppression justification fails the policy (#569).

    Same precedent as :class:`BaselineGateBlockedError`: a ``ValidationError``
    subclass, so every existing ``except ValidationError`` caller keeps working,
    but a *distinct* type so the API layer answers a dedicated code instead of
    the generic ``VALIDATION_ERROR``. The reason policy itself is owned once at
    Layer 1 (:func:`baseline.waivers.validate_waiver_reason`), which raises
    ``baseline.exceptions.GovernanceReasonError``;
    ``AuditService.suppress_finding`` remaps it here (REST/MCP: 400
    ``WAIVER_REASON_REJECTED``).
    """

    error_code = "WAIVER_REASON_REJECTED"


class WaiverFindingNotBlockingError(ValidationError):
    """Raised when a suppression names a finding that is not blocking (#569).

    A waiver accepts a *known* deviation: naming a finding the auditor is not
    currently reporting as a BLOCKER (unknown, or only a WARNING) is refused
    rather than stored — accepting something that does not exist would silently
    suppress it if it ever appeared. 400 ``WAIVER_FINDING_NOT_BLOCKING`` (never
    422: that status is reserved for the Adopt/Modify conflict in the audit
    module).
    """

    error_code = "WAIVER_FINDING_NOT_BLOCKING"


class SuppressionExpiredError(ValidationError):
    """Raised when only an expired waiver row exists for the finding (#569/m1).

    ``get_or_create`` is idempotent and never overwrites ``expires_at``, so
    re-requesting a suppression whose only row has expired would be a silent
    200 no-op — exactly what "Nachvollziehbarkeit statt Verstecken" forbids.
    Answered as 409 ``SUPPRESSION_EXPIRED`` (a conflict with the current state
    of the target resource), not 400: the request is well-formed and
    authorised. Re-granting is deliberately out of scope until the O1
    revoke/re-grant decision.
    """

    error_code = "SUPPRESSION_EXPIRED"


class ProducerContextRequiredError(ValidationError):
    """Raised when a proposal is produced outside an agent/API-key context.

    ADR-019 Decision 3/4 + Zusage 7(f): the MVP production path is explicitly
    limited to agent / API-key principals (MCP ``traceability.suggest_links``).
    A human-bearer REST trigger would otherwise create an unstamped "proposal"
    link with no ``proposed_by``/``proposed_at`` — a silent Human-in-the-Loop
    bypass. The production adapter is therefore **fail-closed**: a context that
    is not ``actor_type == "agent"`` with a non-null ``api_key_id`` is refused
    with this error instead of writing anything.

    A ``ValidationError`` subclass (same precedent as
    :class:`BaselineGateBlockedError`) so every existing ``except
    ValidationError`` caller keeps working, but a *distinct* type so the REST
    layer can answer a dedicated code. HTTP mapping: **409 Conflict**
    (WP3/WP4 register it in the REST/MCP error taxonomy; review finding
    ``003-01``).
    """

    error_code = "PRODUCER_CONTEXT_REQUIRED"


class WorkflowFrozenError(ValidationError):
    """A workflow state marked ``freeze_on_enter`` locks the artifact (P4).

    The frozen artifact may not be moved, re-parented or (re-)allocated.
    Answered with **409 WORKFLOW_FROZEN**; ``details`` carries the state name so
    the client can explain *why* the write was refused.
    """

    error_code = "WORKFLOW_FROZEN"
    http_status = 409

    def __init__(self, message: str, state_name: str) -> None:
        super().__init__(message)
        self.message = message
        self.state_name = state_name
        self.details = {"state": state_name}


class ReleaseStateError(ValidationError):
    """A release was requested from a state that has no release transition.

    The request is well-formed but conflicts with the item's current workflow
    state, so REST answers **409** (with the allowed source states) instead of
    a generic 400.
    """


class ReleaseTooLargeError(ValidationError):
    """A release cascade is well-formed but exceeds the synchronous ceiling.

    ``ReleaseService.release_element`` refuses to run more than
    ``MAX_SYNC_RELEASE_ITEMS`` transitions on a request thread (GH-1804). The
    request is not defective — the same cascade is a legitimate operation, it
    just has to run as a background job. The *dedicated* release route
    therefore answers **202 Accepted** with a ``task_id`` instead of failing:
    it catches this type before the generic ``ValidationError`` branch and
    dispatches ``application.tasks.release_element_async``.

    A ``ValidationError`` subclass (same precedent as
    :class:`BaselineGateBlockedError`) so every existing
    ``except ValidationError`` caller keeps working — and so a transport with
    no async substitute (MCP, a script) still gets a truthful business error
    instead of a 500. ``http_status`` documents that fallback: **400**
    ``RELEASE_TOO_LARGE``, registered in
    ``rest_api.views._EXC_TO_HTTP``/``_EXC_TO_CODE``.

    Attributes:
        total_items: Cascade size that was measured.
        limit: The synchronous ceiling that was exceeded.
        workspace_id: Workspace the cascade belongs to, or ``None`` when the
            caller did not supply it. The REST layer needs it to resolve the
            caller's roles inside the worker; without it, it must not queue a
            job that would fail authorisation.
    """

    error_code = "RELEASE_TOO_LARGE"
    http_status = 400

    def __init__(
        self,
        total_items: int,
        limit: int,
        *,
        workspace_id: UUID | None = None,
    ) -> None:
        super().__init__(
            f"Releasing {total_items} items exceeds the synchronous limit of "
            f"{limit}; the cascade has to run as an asynchronous job."
        )
        self.total_items = total_items
        self.limit = limit
        self.workspace_id = workspace_id
        self.details = [
            {
                "field": "total_items",
                "errors": [
                    f"{total_items} items exceed the synchronous limit of {limit}."
                ],
            }
        ]


class AdoptionHashMismatchError(ValidationError):
    """A document adoption was requested with a stale repository hash.

    The request is well-formed, but the file no longer matches the imported
    source — a state conflict, not a malformed payload. Answered with **409**
    (REST) / ``CONFLICT`` (MCP).
    """


class AllocationConflictError(ValidationError):
    """A generic write tried to create a second ``allocated-to`` edge.

    P2: allocation is N:1. ``TraceLinkService.allocate`` is the one service
    that may replace an existing allocation (delete + insert in one
    transaction); every other writer (generic TraceLink create, REST
    ``/trace-links/``, MCP ``traceability.create_link``) must not silently
    replace it. Answered with **409 CONFLICT** on REST and ``CONFLICT`` on MCP,
    because the request is well-formed but conflicts with the current state.
    """

    error_code = "CONFLICT"
    http_status = 409


class FieldFrozenError(ValidationError):
    """Raised when a write touches a frozen field of a released document.

    Plan F F2-T4 / ADR-026 F-3: once a ``Document`` enters ``Freigegeben`` the
    content fields listed in ``frozen_fields`` are immutable. A write attempt
    is answered with ``409`` ``FIELD_FROZEN`` and
    ``details`` = ``[{"field": "title"}, …]`` (one entry per offending field,
    sorted) — the shape the spec's error envelope publishes.

    A ``ValidationError`` subclass for the same reason as
    :class:`BaselineGateBlockedError`: every existing ``except ValidationError``
    caller keeps working, while the REST layer can answer its own code/status.
    **The REST PR (F2-T5) must register this exact type** in
    ``rest_api.views._EXC_TO_HTTP``/``_EXC_TO_CODE`` (the lookup there is by
    exact type; an unregistered subclass degrades to a 500).
    """

    error_code = "FIELD_FROZEN"
    http_status = 409

    def __init__(self, message: str, details: list[dict] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details if details is not None else []


class DocumentGateFailedError(ValidationError):
    """Raised when a document release fails one or more gates G-1…G-4.

    Plan F F2-T4 / ADR-026 §4.2: ``workflow.precondition_rules`` rule 9
    evaluates the gates on the transition into the document's release state.
    ``application.workflow_facade`` re-raises its ``DOCUMENT_GATE_FAILED``
    verdict as this type so the transport layers get
    ``details`` = ``[{"gate": "G-1"…"G-4", "message": …}, …]`` without parsing
    the message.

    Same ``ValidationError``-subclass precedent as
    :class:`FieldFrozenError`. **F2-T5 must register this exact type** in
    ``rest_api.views._EXC_TO_HTTP``/``_EXC_TO_CODE`` before a document route can
    surface it; today no document endpoint exists, so nothing can leak it.
    """

    error_code = "DOCUMENT_GATE_FAILED"
    http_status = 409

    def __init__(self, message: str, details: list[dict] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details if details is not None else []


class AnchorsPresentError(ValidationError):
    """Raised when deleting a trace link would silently drop inline anchors.

    Plan F F3-T7 / I-3 (#1374): a link that still carries ``InlineAnchor`` rows
    is a trace edge *with a text place*. Deleting it would leave the stored
    token in the markdown but no edge behind it, so the deletion is answered
    with ``409`` ``ANCHORS_PRESENT`` and
    ``details = {"count": n}`` until the caller confirms the exact count with
    ``?confirm_anchor_count=n``. The count is part of the contract: a stale
    confirmation (the anchors changed in between) is refused with the current
    count instead of deleting more than the caller saw.

    A ``ValidationError`` subclass for the same reason as
    :class:`FieldFrozenError`: existing ``except ValidationError`` callers keep
    working, while the REST layer answers its own code/status. **The REST layer
    must register this exact type** in ``rest_api.views._EXC_TO_HTTP``/
    ``_EXC_TO_CODE`` (the lookup there is by exact type).
    """

    error_code = "ANCHORS_PRESENT"
    http_status = 409

    def __init__(self, message: str, count: int) -> None:
        super().__init__(message)
        self.message = message
        self.count = count
        self.details = {"count": count}


class ChangeImpactGateError(ValidationError):
    """Base for the structured change-impact gate refusals (design §4.5).

    Every refusal the ``extended``-rigor change-impact gate can answer is a
    ``ValidationError`` subclass — the established precedent of
    :class:`DocumentGateFailedError` / :class:`BaselineGateBlockedError` — so
    every existing ``except ValidationError`` caller keeps working, while both
    transports can answer a *dedicated* code instead of one opaque sentence.

    Each concrete subclass pins three things:

    * ``error_code`` — the stable wire code (also the internal
      ``EC_CHANGE_IMPACT_*`` marker in ``workflow.precondition_rules``),
    * ``http_status`` — the REST status (409 for every gate refusal; 400 for
      ``POLICY_FORBIDDEN``, 429 for ``RATE_LIMITED``),
    * ``details`` — the machine-readable payload the spec's error table
      publishes (``reason``, ``run_id``/``status``, ``finding_ids``/``count``,
      ``key``).

    Note for the REST layer: ``_service_error_response`` looks exception types
    up by *exact* identity, so every subclass MUST be registered in
    ``rest_api.views_common._EXC_TO_HTTP``/``_EXC_TO_CODE`` or it degrades to
    a 500.
    """

    #: Overridden by every concrete subclass; the empty default keeps an
    #: accidental direct raise loud instead of silently claiming a gate code.
    error_code: str = ""
    http_status: int = 409
    default_message: str = "The change impact gate refused this operation."

    def __init__(
        self,
        message: str | None = None,
        details: dict | None = None,
    ) -> None:
        resolved = message or self.default_message
        super().__init__(resolved)
        self.message = resolved
        self.details = dict(details) if details else {}


class ChangeImpactMissingError(ChangeImpactGateError):
    """No completed analysis exists (``details.reason`` = ``never``/``failed``)."""

    error_code = "CHANGE_IMPACT_MISSING"
    http_status = 409
    default_message = (
        "No completed change-impact analysis exists for this change request. "
        "Run the analysis before submitting it."
    )


class ChangeImpactStaleError(ChangeImpactGateError):
    """The analysis predates a graph/policy/catalog change (``stale``)."""

    error_code = "CHANGE_IMPACT_STALE"
    http_status = 409
    default_message = (
        "The change-impact analysis is stale: the graph, the change set or the "
        "policy changed after it ran. Re-run the analysis."
    )


class ChangeImpactOpenFindingsError(ChangeImpactGateError):
    """Blocking findings are still open (``details`` names ids and count)."""

    error_code = "CHANGE_IMPACT_OPEN_FINDINGS"
    http_status = 409
    default_message = (
        "The change-impact analysis reports open blocking findings. Resolve "
        "or waive them before submitting."
    )


class ChangeImpactIncompleteError(ChangeImpactGateError):
    """The run is truncated or the summary is missing (``reason``)."""

    error_code = "CHANGE_IMPACT_INCOMPLETE"
    http_status = 409
    default_message = (
        "The change-impact analysis is incomplete: the change set is empty, "
        "the run was truncated, or the impact summary is missing."
    )


class ChangeImpactRunningError(ChangeImpactGateError):
    """A run is ``pending``/``running`` (``details`` names ``run_id``/status)."""

    error_code = "CHANGE_IMPACT_RUNNING"
    http_status = 409
    default_message = (
        "A change-impact analysis is still running for this change request. "
        "Wait for it to finish before submitting."
    )


class ChangeImpactTimeoutError(ChangeImpactGateError):
    """The run exceeded its time budget and was marked ``failed``."""

    error_code = "CHANGE_IMPACT_TIMEOUT"
    http_status = 409
    default_message = (
        "The change-impact analysis exceeded its time budget and was marked "
        "failed. Run the analysis again."
    )


class ChangeImpactPolicyForbiddenError(ChangeImpactGateError):
    """Call parameters exceed the policy ceiling (never clamped)."""

    error_code = "CHANGE_IMPACT_POLICY_FORBIDDEN"
    http_status = 400
    default_message = (
        "The requested change-impact parameters exceed the workspace policy."
    )


class ChangeImpactPolicyUnavailableError(ChangeImpactGateError):
    """The preset/feature lookup could not resolve; the gate fails closed."""

    error_code = "CHANGE_IMPACT_POLICY_UNAVAILABLE"
    http_status = 409
    default_message = (
        "The structured change-impact feature could not be resolved for this "
        "workspace; the gate stays closed."
    )


class ChangeSetFrozenError(ChangeImpactGateError):
    """The change set is frozen from ``submitted`` onwards."""

    error_code = "CHANGE_SET_FROZEN"
    http_status = 409
    default_message = (
        "The change set is frozen after submission. Open a new change-request "
        "revision to change its affected items."
    )


class ChangeImpactRateLimitedError(ChangeImpactGateError):
    """The workspace/key day or minute budget for ``analyze_impact`` is spent."""

    error_code = "CHANGE_IMPACT_RATE_LIMITED"
    http_status = 429
    default_message = (
        "The change-impact analysis rate limit for this workspace or API key "
        "is exhausted. Retry later."
    )


class ChangeImpactAdoptConflictError(ValidationError):
    """A finding cannot be adopted into the change set (409 ``CONFLICT``).

    Spec 2026-11-28 §4.5 / plan S5.6: adopting an analysis finding upserts the
    ``(change_request, item_id)`` affected-item row. Re-adopting the same
    finding is idempotent, but an existing row for that artifact in a state
    that contradicts adoption (it is marked ``remove``, or it came from a
    different origin with a different intent) is a genuine conflict: silently
    overwriting it would destroy the recorded decision. Deliberately **not** a
    :class:`ChangeImpactGateError` — this is not a gate refusal, it owns the
    existing ``CONFLICT`` wire code.
    """

    error_code = "CONFLICT"
    http_status = 409
    default_message = (
        "The finding cannot be adopted: the artifact already has an affected "
        "item that conflicts with the adoption. Resolve or remove that row "
        "first."
    )

    def __init__(
        self,
        message: str | None = None,
        details: dict | None = None,
    ) -> None:
        resolved = message or self.default_message
        super().__init__(resolved)
        self.message = resolved
        self.details = dict(details) if details else {}


def is_producer_context(ctx: AuthContext) -> bool:
    """Return whether *ctx* is an authenticated, write-capable API-key producer.

    ADR-019 Decision 3/4 + Zusage 7(f), refined by #1987: what matters is not the
    *label* on the principal but the credential. A producer must carry an API-key
    id (so every proposal is stamped with a stable ``proposed_by``), a scope that
    actually permits content writes, **and** an actor type that is genuinely
    ``"agent"``. The latter is checked through the very same
    :func:`~auth_tenancy.services.authentication.resolve_api_key_actor_type` the
    worker uses, so an agent principal and a user-principal plugin key with the
    explicit ``author`` scope qualify, while a legacy user-principal ``write`` /
    ``admin`` key stays refused: it carries no agent actor and the M2 proposal
    stamp in ``TraceLinkService`` would silently skip it. A genuine bearer
    session has no key id and is refused before either check.

    Imports are deliberately local: ``auth_tenancy.services`` imports
    ``application.base`` through the item-permission service, so a module-level
    import would close an import cycle.
    """
    from auth_tenancy.context import AuthMethod
    from auth_tenancy.models import PRINCIPAL_TYPE_AGENT
    from auth_tenancy.services.authentication import resolve_api_key_actor_type
    from auth_tenancy.services.authorization import (
        Operation,
        required_scope_tier,
        scope_tier,
    )

    if ctx.auth_method != AuthMethod.API_KEY or ctx.api_key_id is None:
        return False
    tier = scope_tier(ctx.scope)
    # A blank/unknown scope is not a write-capable key scope — fail closed.
    if tier is None or tier < required_scope_tier(Operation.WRITE):
        return False
    # ``ctx.actor_type`` is the *already resolved* value from authentication;
    # feeding it back through the shared helper is idempotent for an agent key
    # and still reclassifies a user-principal author key if a caller built the
    # context directly. A user-principal write/admin key resolves to "user" and
    # is refused — same invariant as the Celery worker (follow-up 1).
    return (
        resolve_api_key_actor_type(
            principal_type=ctx.actor_type, scope=ctx.scope
        )
        == PRINCIPAL_TYPE_AGENT
    )


def require_producer_context(ctx: AuthContext) -> None:
    """Fail closed unless *ctx* is an agent/API-key producer context.

    ADR-019 Decision 3/4 + Zusage 7(f): the MVP production path is explicitly
    limited to API-key producers (MCP ``traceability.suggest_links``). A
    human-bearer context would otherwise create an unstamped "proposal" link
    (or, now, a suggestion receipt) with no ``proposed_by`` — a silent
    Human-in-the-Loop bypass. Both :class:`SuggestionService` and the
    ``TraceabilitySuggestService`` producer call this single helper so the
    fail-closed rule cannot drift between them.

    A user-principal key with the explicit ``author`` scope is such a producer
    (#1987): it is a machine credential and resolves to ``actor_type="agent"``
    at authentication time, so the M2 proposal stamp and the self-confirm block
    keep working. A read-only key, a legacy user-principal ``write`` / ``admin``
    key and a human bearer are all refused.

    Raises:
        ProducerContextRequiredError: the context is not an authenticated
            API key with a write-capable scope, a resolving ``agent`` actor and
            a non-null ``api_key_id`` (→ HTTP 409).
    """
    if not is_producer_context(ctx):
        raise ProducerContextRequiredError(
            "Producing a suggestion requires an API-key context with a "
            "write-capable scope, an agent actor (principal_type='agent' or an "
            "explicit 'author' scope) and an api_key_id. A human bearer "
            "session, a read-only key and a legacy user-principal write/admin "
            "key are refused fail-closed to prevent an unstamped, unreviewed "
            "proposal."
        )


class OptimisticLockError(RuntimeError):
    """Raised when an update targets a stale version (REQ-L2-AS-004)."""


def require_capture_context(ctx: AuthContext) -> None:
    """Fail closed unless *ctx* may produce a capture suggestion (ADR-032 D2).

    The listen mode needs a credential that may turn free text into proposals
    without gaining the right to *decide* one, and without forcing every client
    to hold two keys (spec §4.5, option c). That is the ``capture`` right on the
    API key: one orthogonal boolean, consulted by exactly one call.

    The gate still requires what the receipt's provenance requires:

    * an **API-key** context with a non-null ``api_key_id`` — ``proposed_by`` is
      stamped from it, and a human bearer would create an unstamped proposal
      (the ADR-019 Zusage 7(f) failure mode),
    * a **write-capable scope** — a read-only key must not cause writes even
      indirectly,
    * ``ApiKey.capture_enabled`` — the explicit grant.

    It deliberately does **not** require ``actor_type == "agent"``: the whole
    point of a separate right is that the operator grants it, not the label.
    Accepting a proposal remains human-only regardless (ADR-019 Zusage 7(c)),
    so widening this gate cannot produce a silent human-in-the-loop bypass.

    Raises:
        ProducerContextRequiredError: any of the three conditions is missing.
            One error type for all three: the contract requires the code
            ``PRODUCER_CONTEXT_REQUIRED`` and the message names the reason.
    """
    from auth_tenancy.context import AuthMethod
    from auth_tenancy.models import ApiKey
    from auth_tenancy.services.authorization import (
        Operation,
        required_scope_tier,
        scope_tier,
    )

    if ctx.auth_method != AuthMethod.API_KEY or ctx.api_key_id is None:
        raise ProducerContextRequiredError(
            "Capturing a suggestion requires an API-key context with an "
            "api_key_id, so the proposal carries a stable proposed_by. A human "
            "bearer session is refused fail-closed."
        )

    tier = scope_tier(ctx.scope)
    if tier is None or tier < required_scope_tier(Operation.WRITE):
        raise ProducerContextRequiredError(
            "Capturing a suggestion requires a write-capable key scope "
            "(author or admin). A read_only key is refused."
        )

    row = (
        ApiKey.objects.filter(id=ctx.api_key_id)
        .values_list("capture_enabled", flat=True)
        .first()
    )
    if row is None:
        raise ProducerContextRequiredError(
            "The API key for this context is not available; cannot verify the "
            "'capture' right."
        )
    if not row:
        raise ProducerContextRequiredError(
            "This API key has not been granted the 'capture' right "
            "(capture_enabled=false). Grant it on the key to use "
            "suggestion.capture."
        )


# ``LlmNotConfiguredError`` is defined once in ``llm_adapter.errors`` and
# imported at the top of this module (#2320). It used to be *redefined* here as
# a second ``RuntimeError`` subclass, so an ``except LlmNotConfiguredError``
# imported from this module did not catch the instance ``llm_adapter.providers``
# raises (and vice versa). The name stays in ``__all__`` below, and
# ``application.services`` re-exports it, so both public import paths keep
# resolving to the one canonical class.

#: Exact LLM error-code -> typed-exception mapping (#2316).
#:
#: The ``llm_adapter`` router returns structured ``{"error": {"code": ...}}``
#: dicts instead of raising. Application services turn those back into typed
#: exceptions so a transport can answer with a registered JSON-RPC code — but
#: ONLY for the codes listed here. Matching by substring classified
#: ``BROKER_NOT_CONFIGURED`` as ``LlmNotConfiguredError`` purely because it
#: contains ``NOT_CONFIGURED``; the lookup below is exact, so an unlisted code
#: (``BROKER_NOT_CONFIGURED``, ``LLM_PROVIDER_ERROR``, …) stays on the caller's
#: generic path and is never given an LLM classification.
LLM_ERROR_EXCEPTIONS: dict[str, type[Exception]] = {
    LLM_NOT_CONFIGURED: LlmNotConfiguredError,
    LLM_CAPABILITY_DISABLED: LlmCapabilityDisabledError,
}


def llm_error_for_code(code: str, message: str) -> Exception | None:
    """Return the typed exception for an exact LLM error *code*, else ``None``.

    Callers raise the returned instance for a listed code and fall through to
    their generic ``ValueError`` path when ``None`` is returned (#2316).
    """
    exception_type = LLM_ERROR_EXCEPTIONS.get(code)
    if exception_type is None:
        return None
    return exception_type(message)


class WorkflowInitializationFailedError(RuntimeError):
    """Raised when an artifact's backing workflow state cannot be created.

    P2.13: an artifact without a ``WorkflowItemState`` row is not a usable
    artifact — every later transition, release gate and resume would run on the
    ``state_reader`` fallback instead of the workspace's real lifecycle. The
    create transaction must therefore roll back as a whole (entity row, backing
    ``Artifact``, local ``uid`` allocation and audit entries), and the caller
    gets a visible, non-internal error instead of a half-created row.

    The original failure stays in the server log (``logger.exception`` with the
    entity/workspace ids and no bodies or tokens); the message carried by this
    exception is a fixed, localised-safe sentence that never includes the
    cause, so both transports may surface it verbatim.

    REST: **503** ``WORKFLOW_INIT_FAILED``. MCP: ``INTERNAL_ERROR`` with a static
    sentence (the tool-facing fault is a server-side initialisation failure, not
    a caller mistake).
    """


# ---------------------------------------------------------------------------
# ServiceBase
# ---------------------------------------------------------------------------


class ServiceBase:
    """Abstract base for all ApplicationService domain services.

    Provides cross-cutting capabilities:
      - Auth/permission assertion (REQ-L2-AS-021)
      - Tenant context propagation (REQ-L2-AS-022)
      - AuditLog write shortcut (REQ-L2-AS-019)
      - DomainEvent emission via Transactional Outbox (REQ-L2-AS-029)

    Convention: all public write methods must call _set_tenant_context(ctx)
    at entry and wrap the DB operations in @atomic_transaction (via
    persistence.transactions) or an explicit TransactionContextManager.
    """

    # ---------- Auth / Permission ----------

    @staticmethod
    def _assert_permission(ctx: AuthContext, required_role: str) -> None:
        """Raise PermissionDeniedError if ctx does not have *required_role*.

        REQ-L2-AS-021: Auth context is forwarded and checked before any operation.
        """
        if not ctx.has_role(required_role):
            raise PermissionDeniedError(
                f"Permission denied: role '{required_role}' required, "
                f"user has {ctx.active_roles}"
            )

    @staticmethod
    def _assert_write_permission(ctx: AuthContext) -> None:
        """Raise PermissionDeniedError unless *ctx* holds a role that permits WRITE.

        Positive check against the RBAC matrix (AuthorizationService), not a
        deny-list of known-bad role sets: an empty role tuple (no UserRole row
        resolved) or any role unrecognised by the matrix is fail-closed, i.e.
        denied, instead of silently allowed. This is the last line of defence
        for all callers in application/*_service.py (REQ-L2-AS-021).

        Imported lazily: auth_tenancy.services.__init__ imports
        auth_tenancy.services.item_permission, which imports
        application.base.ServiceBase — a module-level import here would
        create a circular import at package-init time.
        """
        from auth_tenancy.services.authorization import AuthorizationService, Operation

        decision = AuthorizationService().decide_access(
            ctx.active_roles, Operation.WRITE
        )
        if not decision.allow:
            raise PermissionDeniedError(
                f"Permission denied: write operation requires at least 'editor' "
                f"role, user has {ctx.active_roles}"
            )

    @staticmethod
    def _assert_item_write_permission(
        ctx: AuthContext,
        artifact_id: UUID | None,
        *,
        workspace_id: UUID,
    ) -> None:
        """Enforce the item-level rule set on a write/delete path (issue #1716).

        The coarse RBAC matrix only says "this role may write somewhere".
        :class:`~auth_tenancy.models.ItemPermission` can restrict that further
        *per workspace and per artifact* — and before this helper existed the
        CRUD services never consulted it, so an editor could edit or delete an
        artifact an admin had explicitly locked down (and an explicit ``none``
        rule was indistinguishable from "no rule" on any write path).

        Resolution is delegated to
        :meth:`~auth_tenancy.services.item_permission.ItemPermissionService.check_permission`
        **directly**, not through
        :class:`~application.effective_permission_service.EffectivePermissionService`:
        the merged decision collapses ``read`` and ``deny`` into "not allowed",
        but the two must answer differently here (a ``read`` grant on a
        write path is a permission problem → 403; an explicit ``none`` must not
        confirm the artifact exists → 404). ``PermissionDecision.has_explicit_rule``
        is the structured discriminator for "no rule at all", so a reason string
        never drives the decision.

        Semantics:
          * no item-level rule → return (RBAC alone decides; unchanged path),
          * ``write`` → return,
          * ``read`` → :class:`PermissionDeniedError` (mapped to 403),
          * ``none``/``deny`` → :class:`NotFoundError` (mapped to 404, so the
            rule cannot be used as an existence oracle).

        The caller must have armed the tenant context
        (:meth:`_set_tenant_context`) — ``check_permission`` is tenant-scoped.
        A caller that skips it cannot resolve a tenant-scoped rule and is left
        to the RBAC check and its own tenant-scoped load. The helper does not
        repeat the RBAC check that :meth:`_assert_write_permission` performed.

        Args:
            ctx: Authenticated caller.
            artifact_id: Backing ``persistence.Artifact`` id of the target, or
                ``None`` when the row has no artifact (legacy rows) — the
                workspace-wide rule still applies then.
            workspace_id: Workspace the target belongs to.
        """
        from auth_tenancy.models import ITEM_PERMISSION_READ, ITEM_PERMISSION_WRITE
        from auth_tenancy.services.item_permission import ItemPermissionService

        # Defensive normalisation: only real ORM values can address a rule.
        # A non-UUID here means the caller (or a test double) never had a
        # persisted row to restrict, and querying with it would raise inside
        # Django's UUID coercion instead of answering "no rule".
        if not TenantContext.is_set():
            # No active tenant means no tenant-scoped rule can be resolved.
            # Every live REST/MCP write arms the context first
            # (``_set_tenant_context``); only a direct service caller that
            # deliberately skips it lands here, and such a caller cannot read
            # or write a tenant-scoped row at all. Do not arm it here: the
            # service's own (often patched) context is authoritative.
            return
        if not isinstance(ctx.user_id, UUID) or not isinstance(workspace_id, UUID):
            return
        if artifact_id is not None and not isinstance(artifact_id, UUID):
            return

        try:
            decision = ItemPermissionService().check_permission(
                user_id=ctx.user_id,
                workspace_id=workspace_id,
                artifact_id=artifact_id,
            )
        except NotFoundError:
            # No visible workspace/artifact under the caller's tenant: the item
            # layer has no rule to apply, and the service's own tenant-scoped
            # load below decides (normally 404). This also keeps direct service
            # unit tests with mocked ORM rows green; a real rule always returns
            # a decision, not NotFoundError.
            return

        if not decision.has_explicit_rule:
            return
        if decision.level == ITEM_PERMISSION_WRITE:
            return
        if decision.level == ITEM_PERMISSION_READ:
            raise PermissionDeniedError(
                "Permission denied: an item-level rule grants read-only access "
                "to this artifact."
            )
        raise NotFoundError(
            f"Artifact {artifact_id} not found"
            if artifact_id is not None
            else "No writable artifact for this item-level rule"
        )

    @staticmethod
    def _assert_item_read_permission(
        ctx: AuthContext,
        artifact_id: UUID | None,
        *,
        workspace_id: UUID,
    ) -> None:
        """Enforce an explicit item-level deny on a read path (SEC-01).

        Mirror of :meth:`_assert_item_write_permission` for reads. The coarse
        RBAC matrix only says "this role may read somewhere"; an explicit
        ``none`` rule must narrow that per artifact. Before this helper, the
        entity CRUD read paths ignored it, so a requirement an admin had
        explicitly denied stayed readable through ``GET /requirements/<id>/``,
        the list endpoint and MCP.

        The decision is the one
        :meth:`~auth_tenancy.services.item_permission.ItemPermissionService.check_permission`
        produces, never a comparison against a raw rule level: a ``none`` rule
        (artifact-scoped *or* workspace-wide) resolves to ``level="deny"``, not
        to the literal ``"none"``, so ``has_explicit_rule and not is_allowed``
        is the only correct discriminator. Comparing ``level`` to
        ``ITEM_PERMISSION_NONE`` made the deny branch unreachable and let an
        explicitly denied artifact render.

        Semantics:
          * no item-level rule → return (closed-world default; RBAC alone
            decides),
          * explicit ``read``/``write`` rule → return,
          * explicit ``none`` rule → :class:`NotFoundError` (404, so the read
            cannot confirm the artifact's existence) — the same answer
            :meth:`_assert_item_write_permission` gives for a deny,
          * no active tenant context → :class:`PermissionDeniedError` (403):
            the rule cannot be evaluated, so the read must not silently
            proceed as if no rule existed (fail-closed, H-29).
        """
        from auth_tenancy.services.item_permission import ItemPermissionService

        # Defensive normalisation first: only real ORM values can address a
        # rule. A non-UUID here means the caller (or a test double) never had a
        # persisted row to restrict, so there is nothing to fail closed on.
        user_id = getattr(ctx, "user_id", None)
        if not isinstance(user_id, UUID) or not isinstance(workspace_id, UUID):
            return
        if artifact_id is not None and not isinstance(artifact_id, UUID):
            return

        if not TenantContext.is_set():
            # Cannot resolve a tenant-scoped rule → deny instead of allowing
            # (audit H-29). Every live REST/MCP read arms the context first in
            # ``_set_tenant_context``; only a caller that deliberately skipped
            # it lands here, and it must not get an unchecked read.
            raise PermissionDeniedError(
                "Permission denied: no tenant context is active, so item-level "
                "read permissions cannot be evaluated."
            )

        try:
            decision = ItemPermissionService().check_permission(
                user_id=user_id,
                workspace_id=workspace_id,
                artifact_id=artifact_id,
            )
        except NotFoundError:
            return

        if decision.has_explicit_rule and not decision.is_allowed:
            raise NotFoundError(
                f"Artifact {artifact_id} not found"
                if artifact_id is not None
                else "Artifact not found"
            )

    @classmethod
    def _apply_item_read_filter(cls, qs, ctx: AuthContext, workspace_id: UUID):
        """Apply the item-level ``none`` filter only when a rule exists.

        Returns *qs* unchanged when the caller has no ``none`` rule in this
        workspace. That keeps the common path byte-identical to the query it
        was before (the requirement-list index plan in
        ``persistence/tests/test_requirement_list_index_1400.py`` depends on it)
        and tolerates services called with a minimal context in unit tests.
        ``TenantContextNotSetError`` during collection is impossible: the
        tenant is set by ``ServiceBase._set_tenant_context`` in production and
        the caller is left untouched when it is not.
        """
        if not TenantContext.is_set():
            return qs
        user_id = getattr(ctx, "user_id", None)
        if not isinstance(user_id, UUID) or not isinstance(workspace_id, UUID):
            return qs
        from auth_tenancy.models import ITEM_PERMISSION_NONE, ItemPermission

        has_deny = ItemPermission.objects.filter(
            user_id=user_id,
            workspace_id=workspace_id,
            permission_level=ITEM_PERMISSION_NONE,
        ).exists()
        if not has_deny:
            return qs
        return qs.filter(cls._item_read_rule_q(ctx, workspace_id))

    @staticmethod
    def _item_read_rule_q(ctx: AuthContext, workspace_id: UUID) -> Q:
        """Return the ``Q`` hiding rows an explicit ``none`` rule denies.

        Same precedence as :class:`ItemPermissionService`: an artifact-scoped
        rule overrides the workspace-wide rule, only an explicit rule has an
        opinion, ``read``/``write`` never hide. Applied inside the queryset so
        pagination counts do not leak a hidden row's existence.
        """
        from auth_tenancy.models import ITEM_PERMISSION_NONE, ItemPermission

        user_id = getattr(ctx, "user_id", None)
        rules = ItemPermission.objects.filter(
            user_id=user_id, workspace_id=workspace_id
        )
        workspace_none = rules.filter(
            artifact__isnull=True, permission_level=ITEM_PERMISSION_NONE
        ).exists()
        denied = rules.filter(
            artifact__isnull=False, permission_level=ITEM_PERMISSION_NONE
        ).values("artifact_id")
        if workspace_none:
            kept = (
                rules.filter(artifact__isnull=False)
                .exclude(permission_level=ITEM_PERMISSION_NONE)
                .values("artifact_id")
            )
            return Q(artifact_id__isnull=True) | Q(artifact_id__in=kept)
        return ~Q(artifact_id__in=denied)

    # ---------- Tenant Context ----------

    @staticmethod
    def _set_tenant_context(ctx: AuthContext) -> None:
        """Propagate tenant_id from *ctx* into the thread-local ORM filter.

        REQ-L2-AS-022: Every DB query is scoped to the active tenant.
        """
        TenantContext.set_tenant(ctx.tenant_id)

    # ---------- AuditLog ----------

    @staticmethod
    def _audit(
        ctx: AuthContext,
        operation: str,
        entity_type: str,
        entity_id: UUID,
        change_reason: str | None = None,
        details: dict | None = None,
    ) -> None:
        """Write a synchronous AuditLog entry inside the current transaction.

        REQ-L2-AS-019: Every write operation produces an audit entry.
        The entry is written in the same transaction as the mutation;
        a rollback removes both (atomic consistency, REQ-L2-AL-004).

        Codeberg #313: this call is a silent no-op while an
        ``audit.services.mcp_audit_handoff()`` context is active on the
        current thread — an MCP tool handler uses that to suppress this
        entry for the one service call whose write it is about to
        re-log itself (with MCP enrichment) via
        ``mcp_server.tools.base.write_mcp_audit``. See
        ``audit.services.log_write`` for the actual check.
        """
        try:
            from audit.services import log_write

            # Spec §3: the actor type is decided at the auth layer (an ApiKey
            # with principal_type="agent"), not reconstructed here. Previously
            # hardcoded to "user", which made every agent write look human.
            #
            # Defensive fallback: countless existing unit tests construct
            # `ctx` as a bare MagicMock() without setting .actor_type, which
            # was harmless while this method never read it. A Mock's
            # auto-generated attribute is not "user"/"agent", and AuditEntry
            # enforces that choice via full_clean() — normalize here rather
            # than let an audit-log field the caller never meant to control
            # fail an otherwise-valid business operation.
            actor_type = ctx.actor_type if ctx.actor_type in ("user", "agent") else "user"
            # #399: `details` is now persisted (ADR-10 groundwork) instead of
            # being dropped by the v1 writer. Agent writes ALWAYS carry the
            # `client_name` label — even when the caller passes no `details`
            # (existing contract REQ-L2-AL-002 / #913, guarded by
            # application/tests/test_audit_actor_type.py). Non-agent writes
            # without caller `details` still store SQL NULL (default unchanged).
            audit_details = details
            if actor_type == "agent" and ctx.agent_label:
                audit_details = {**(details or {}), "client_name": ctx.agent_label}

            log_write(
                actor=str(ctx.user_id),
                actor_type=actor_type,
                operation=operation,
                entity_type=entity_type,
                entity_id=entity_id,
                change_reason=change_reason,
                details=audit_details,
            )
        except Exception:
            logger.exception(
                "ServiceBase._audit: failed to write audit entry "
                "op=%s entity_type=%s entity_id=%s",
                operation,
                entity_type,
                entity_id,
            )
            raise

    # ---------- Baseline drift (#399) ----------

    @staticmethod
    def _baseline_drift_details(
        artifact_id: UUID, ctx: AuthContext
    ) -> dict | None:
        """Return ``{"baseline_drift": [...]}`` for an edit's audit entry.

        #399 (cluster 5, decision D1): membership in a baseline produces a
        visible drift marking, not a hard block. The *audit trail* is where the
        marking is durable, so every edit of a baselined artifact records which
        baselines it drifted from.

        Fail-open on purpose: drift detection is a label, not an approval, so
        an error while computing it must never fail the edit
        (``logger.exception`` and ``None`` = "no drift details").

        Returns ``None`` when the artifact is in no baseline, when nothing
        drifted, or when detection failed.

        The payload is persisted on the edit's ``AuditEntry.details`` (nullable
        JSON, ADR-10 groundwork — see ``audit.models.AuditEntry.details``), so
        the marking outlives the request. The drift summary is separately
        observable via ``GET /artifacts/{id}/baseline-membership/``.
        """
        try:
            from application.baseline_facade import BaselineFacade

            memberships = BaselineFacade().memberships_for_artifact(
                artifact_id, ctx
            )
            drifted = [m for m in memberships if m.drifted]
            if not drifted:
                return None
            return {
                "baseline_drift": [
                    {
                        "baseline_id": str(m.baseline_id),
                        "scope": m.scope,
                        "baselined_version": m.baselined_version,
                        "current_version": m.current_version,
                        "drift_known": m.drift_known,
                    }
                    for m in drifted
                ]
            }
        except Exception:  # noqa: BLE001 — never fail the edit for a label
            logger.exception(
                "ServiceBase._baseline_drift_details: drift lookup failed for %s",
                artifact_id,
            )
            return None

    # ---------- DomainEvent emission ----------

    @staticmethod
    def _emit_event(event: DomainEvent) -> None:
        """Write *event* to the outbox inside the current transaction.

        Transaction boundary (REQ-073, see docs/ARCHITECTURE.md):
        the outbox row is INSERTed synchronously, in the same transaction as the
        mutation — exactly like ``_audit``. A rolled back transaction therefore
        produces no event, and a crash cannot separate the two. *Delivery* to
        subscribers still happens asynchronously afterwards, driven by
        ``application.dispatch_outbox_events``.

        SA-02: this used to defer the INSERT to a ``transaction.on_commit``
        hook, which left a window between COMMIT and the callback in which a
        crash lost the event permanently.

        Must be called inside an active ``transaction.atomic()`` block. Failures
        of the outbox INSERT propagate and roll the caller's mutation back —
        see ``DomainEventBus.publish``.

        REQ-L2-AS-029: Event is atomically bound to the current transaction.
        """
        get_event_bus().publish(event)

    # ---------- Helpers ----------

    @staticmethod
    def _make_event(
        event_type: str,
        entity_id: UUID,
        workspace_id: UUID,
        payload: dict | None = None,
    ) -> DomainEvent:
        """Construct a DomainEvent with optional extra payload."""
        return DomainEvent(
            event_type=event_type,
            entity_id=entity_id,
            workspace_id=workspace_id,
            payload=payload or {},
        )


__all__ = [
    "AdoptionHashMismatchError",
    "AllocationConflictError",
    "AnchorsPresentError",
    "BaselineGateBlockedError",
    "ChangeImpactAdoptConflictError",
    "ChangeImpactGateError",
    "ChangeImpactIncompleteError",
    "ChangeImpactMissingError",
    "ChangeImpactOpenFindingsError",
    "ChangeImpactPolicyForbiddenError",
    "ChangeImpactPolicyUnavailableError",
    "ChangeImpactRateLimitedError",
    "ChangeImpactRunningError",
    "ChangeImpactStaleError",
    "ChangeImpactTimeoutError",
    "ChangeSetFrozenError",
    "DocumentGateFailedError",
    "FieldFrozenError",
    "LLM_ERROR_EXCEPTIONS",
    "LlmNotConfiguredError",
    "NotFoundError",
    "OptimisticLockError",
    "PermissionDeniedError",
    "ProducerContextRequiredError",
    "ReleaseStateError",
    "ReleaseTooLargeError",
    "ServiceBase",
    "SuppressionExpiredError",
    "ValidationError",
    "WaiverFindingNotBlockingError",
    "WaiverReasonPolicyViolation",
    "WorkflowFrozenError",
    "WorkflowInitializationFailedError",
    "is_producer_context",
    "llm_error_for_code",
    "require_capture_context",
    "require_producer_context",
]
