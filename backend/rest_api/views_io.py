"""
COMP-RA-001 HttpEndpointController — views_io — extracted from rest_api/views.py (content-sensible split; public import surface preserved by the facade)..

leaf_id : COMP-RA-001
req_id  : REQ-L2-RA-001 (CRUD endpoints), REQ-L2-RA-003 (performance),
          REQ-L2-RA-007 (audit-log delegation), REQ-L2-RA-009 (error format),
          REQ-L2-RA-012 (no business logic)
          REQ-L3-RA001-001 through REQ-L3-RA001-004

Architecture:
  docs/se/L1/Gesamtsystem/L2/RestApiAdapterSystem/Components/
    COMP-RA-001_HttpEndpointController/L3_COMP-RA-001_HttpEndpointController_Architecture.md

Interfaces:
  IF-RA-EXT-IN-001/002  <- HTTP requests from API clients / ReactFrontend
  IF-RA-EXT-OUT-001     -> JSON responses
  IF-RA-EXT-OUT-005     -> ApplicationService (single entry point, ADR-01)
  IF-RA-INT-001         -> COMP-RA-003 AuthEnforcer (via DRF auth classes in settings)
  IF-RA-INT-002         -> COMP-RA-004 PresetGuard (PresetGateMixin)
  IF-RA-INT-003         <-> COMP-RA-002 DataSerializer (serializers)

Design decisions:
  - DRF ViewSets per entity; DRF Router for URL registration.
  - No business logic in views (REQ-L3-RA001-004).
  - All ApplicationService exceptions mapped to HTTP codes without stack-trace leakage.
  - Audit context is passed through to ApplicationService via AuthContext
    (actor identity, operation type carried implicitly by service method).
  - Queryset optimized with select_related/prefetch_related (REQ-L2-RA-013).
"""
from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable, Mapping
from functools import wraps
from typing import Any
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db.models import ProtectedError, QuerySet
from django.http import FileResponse, Http404, HttpResponse
from django.utils import timezone
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiRequest,
    OpenApiResponse,
    OpenApiTypes,
    extend_schema,
    inline_serializer,
)
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, NotFound
from rest_framework.negotiation import BaseContentNegotiation
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

# #1240: the AI-derivation flows signal an unparseable provider response with
# this dedicated exception. It is registered in the exact-type maps below so the
# generic ``except Exception`` branch on those routes answers a described 502
# instead of an opaque 500. #1416 adds the cause-specific subclasses: a provider
# timeout (504 LLM_TIMEOUT), an unavailable provider (503 LLM_UNAVAILABLE) and
# an exhausted daily token budget (429 LLM_TOKEN_LIMIT_EXCEEDED).
from application.ai_derivation_service import (
    LlmProviderTimeoutError,
    LlmProviderUnavailableError,
    LlmResponseError,
    LlmTokenLimitExceededError,
)
from application.artifact_attribute_gateway import (
    ArtifactAttributeGateway,
    AttributeValues,
    artifact_system_fields,
    transport_field_names,
)
from application.base import (
    AdoptionHashMismatchError,
    AllocationConflictError,
    ReleaseStateError,
    ReleaseTooLargeError,
    WorkflowFrozenError,
    AnchorsPresentError,
    DocumentGateFailedError,
    FieldFrozenError,
    ProducerContextRequiredError,
    SuppressionExpiredError,
    WaiverFindingNotBlockingError,
    WaiverReasonPolicyViolation,
)
# Plan F F4.4 (PR-F11b): the transport half of the additive rollback. The
# service itself is merged (PR-F11a) and is used unchanged — this import only
# adds the error classes to the exact-type HTTP maps below.
from application.baseline_rollback_service import (
    BaselineRollbackService,
    RollbackAlreadyAppliedError,
    RollbackConflictError,
    RollbackEmptyError,
    RollbackError,
    RollbackForbiddenError,
    RollbackNotApprovedError,
    RollbackPlanStaleError,
    RollbackTooLargeError,
)
from application.change_request_service import ChangeRequestDTO
# R3 batch write (docs/superpowers/plans/2026-11-15-document-view-on-document.md):
# one transaction over several artifacts; the entries are built from the
# validated request body, so the service never sees transport data.
from application.bulk_update_service import (
    BulkEntry,
    BulkUpdateService,
    MAX_ENTRIES as MAX_BULK_ENTRIES,
    MAX_TRANSITION_IDS as MAX_BULK_TRANSITION_IDS,
)
# R1 reading view (docs/superpowers/plans/2026-11-15-document-view-on-document.md):
# one read object, no write path.
from application.document_reading_service import DocumentReadingService
# Plan F F2-T5 (PR-F18a): the Document artifact's single write entry point
# (ADR-01). Exposed over REST here; MCP follows in F2-T6.
from application.document_service import DocumentService
from application.goal_service import GoalService
from application.import_idempotency import (
    IdempotencyConflict,
    compute_fingerprint,
)
from application.import_idempotency import (
    abort as abort_idempotency_key,
)
from application.import_idempotency import (
    begin as begin_idempotency_key,
)
from application.import_idempotency import (
    finalize_success as finalize_idempotency_success,
)
from application.main_goal_service import MainGoalService
# Plan B B6-T2 (#879): the Milestone write entry point (ADR-01).
from application.milestone_service import MilestoneService
# Plan F F3-T5: the WorkItem artifact's single write entry point (ADR-01).
from application.work_item_service import WorkItemService
from application.requirement_bundle_formatters import (
    format_bundle_csv,
    format_bundle_json,
    format_bundle_markdown,
)
from application.requirement_bundle_service import (
    BundleDepthExceededError,
    RequirementBundleQueryService,
    describe_attribute_schema,
)
from application.requirement_update import RequirementUpdate
from application.services import (
    AdrService,
    ArchitectureService,
    ArtifactDiffService,
    ArtifactService,
    BaselineFacade,
    BaselineGateBlockedError,
    BaselineTagValidationError,
    ChangeRequestService,
    ExportService,
    GlossaryService,
    ImportService,
    IssueService,
    NotFoundError,
    OptimisticLockError,
    PermissionDeniedError,
    PgVectorUnavailableError,
    ReqifExportService,
    ReqifImportResult,
    ReqifImportService,
    ReqifParseError,
    RequirementService,
    RiskService,
    SearchService,
    TestRunService,
    TestService,
    TraceLinkService,
    ValidationError,
    WorkflowFacade,
    WorkspaceService,
)
from application.generic_export_service import GenericArtifactExportService
from application.workspace_snapshot_service import WorkspaceSnapshotService
from application.zip_snapshot_export_service import ZipSnapshotExportService

# GH-914: the trace-link proposal guard raises a service-local exception, like
# BundleDepthExceededError above — imported from its own module rather than
# re-exported through application.services (which only carries the shared
# persistence-layer exceptions).
from application.trace_link_service import AgentSelfConfirmError

# #1084: service-local exception of the workspace hard delete, imported from its
# own module for the same reason as AgentSelfConfirmError above.
from application.workspace_service import BaselineImmutabilityError
from audit.query import AuditLogQuery, AuditQueryFilters
from link_types.defaults import (
    default_decomposition_link_type,
    default_trace_link_type,
)
from presets.exceptions import CrossTenantWorkspaceError
from reqogniloom.health import sunset_header_value
from rest_api.auth_enforcer import get_auth_context
from rest_api.mixins import (
    ETagMixin,
    FreeTextSanitizationMixin,
    IfMatchMismatch,
    InvalidIfMatch,
    WorkflowTransitionsMixin,
)
from rest_api.not_found import ROUTE_NOT_FOUND_MESSAGE

logger = logging.getLogger(__name__)

# SEC-03: hard per-request cap for the CSV and ReqIF import bodies. Both views
# read the upload fully into memory (they need the bytes for the idempotency
# fingerprint and the parser), so an unbounded body is a single-worker OOM.
# 25 MiB is far above any realistic import and far below the container limit.
_MAX_IMPORT_BYTES = 25 * 1024 * 1024
# INT-06 (findings 075/077/090): the shared error-response schema for the
# documented error cases on the audited endpoints.
from rest_api.openapi import ErrorResponseSerializer
from rest_api.preset_guard import PresetError, PresetGateMixin
from rest_api.query_params import (
    parse_bool_param,
    parse_change_reason,
    parse_include_outdated,
    parse_int_param,
    parse_page,
    parse_uuid_param,
    parse_workspace_id,
    reject_unknown_query_params,
    require_non_empty_param,
    validate_include_flag,
)
from rest_api.platform_schema_serializers import (
    AllocationListResponseSerializer,
    AttributeSchemaEntrySerializer,
    BundleCompressionStatusSerializer,
    ConsistencyStatusSerializer,
    GroupCreateRequestSerializer,
    GroupListResponseSerializer,
    GroupMemberAddRequestSerializer,
    GroupMemberMoveRequestSerializer,
    GroupMemberRemoveRequestSerializer,
    GroupMembersResponseSerializer,
    GroupMoveMemberResponseSerializer,
    GroupSerializer,
    RequirementHistoryResponseSerializer,
)
from rest_api.schema import ReqLoAutoSchema
from rest_api.serializers import (
    AdrSerializer,
    ArchitectureAllocationCoverageSerializer,
    ArchitectureElementSerializer,
    ArtifactSerializer,
    BaselineDiffSerializer,
    BaselineRollbackApplyRequestSerializer,
    BaselineRollbackPreviewSerializer,
    BaselineRollbackRequestResponseSerializer,
    BaselineRollbackRequestSerializer,
    BaselineRollbackResultSerializer,
    BaselineSerializer,
    BaselineSummarySerializer,
    BaselineTagsRequestSerializer,
    BaselineTagsResponseSerializer,
    BulkTransitionRequestSerializer,
    BulkTransitionResponseSerializer,
    BulkUpdateRequestSerializer,
    BulkUpdateResponseSerializer,
    ChangeRequestSerializer,
    CsvImportReportSerializer,
    DocumentSerializer,
    DocumentReadingSerializer,
    GlossaryTermSerializer,
    GoalSerializer,
    ImpactNodeSerializer,
    IssueSerializer,
    MainGoalSerializer,
    MilestoneBindBaselineSerializer,
    MilestoneRecordAuditSerializer,
    MilestoneSerializer,
    NeedValidationCoverageResponseSerializer,
    RequirementSerializer,
    ResolvedArtifactSerializer,
    RiskSerializer,
    SimilarRequirementSerializer,
    SimilarTraceLinkSerializer,
    StakeholderNeedSerializer,
    StandardPagination,
    TestCaseSerializer,
    TestRunResultBulkSerializer,
    TestRunResultSerializer,
    TestRunSerializer,
    TraceLinkPagination,
    TraceLinkSerializer,
    TracePathSerializer,
    WorkflowDefinitionSerializer,
    WorkItemSerializer,
    WorkspaceSerializer,
    build_error_response,
    detect_lang,
    extract_preset_tier,
    reject_unknown_fields,
)


from .views_common import (
    _service_error_response,
)




def _with_request_id(body: dict[str, Any]) -> dict[str, Any]:
    """Add ``request_id`` to an error envelope body (ADR-014 §1, finding 077).

    The ``X-Request-ID`` response header already exists
    (``reqogniloom.middleware.RequestIdMiddleware``); ADR-014 §1 mirrors the
    same correlation id into the error body so a client can correlate a failed
    request with the server log without depending on a header alone. The copy
    is additive and null when no request context is active (e.g. direct view
    calls in unit tests), never a fabricated id.
    """
    from reqogniloom.middleware import get_request_id

    error = body.get("error")
    if isinstance(error, dict) and "request_id" not in error:
        error["request_id"] = get_request_id()
    return body



# ---------------------------------------------------------------------------
# SearchViewSet — Full-text search across Requirements, ArchitectureElements,
# and TestCases (COMP-AS-010 SearchService).
# REQ-L1-020, REQ-L3-SEARCH-001 through REQ-L3-SEARCH-009
# ---------------------------------------------------------------------------


class _SearchHitSerializer(serializers.Serializer):
    """One ``/api/v1/search/`` result row (documentation-only serializer)."""

    id = serializers.CharField()
    artifact_type = serializers.CharField()
    title = serializers.CharField()
    description = serializers.CharField(allow_blank=True)
    relevance_score = serializers.FloatField(
        help_text=(
            "Absolute relevance in [0, 1] — a real similarity, not a rank "
            "position (issue #2260). Semantic hits carry the clamped cosine "
            "similarity, lexical hits the normalized exact/substring tier, "
            "full-text hits the clamped ts_rank; a hit matched by several "
            "passes carries the strongest of them. A floor set on this value "
            "(min_score) is therefore a relevance filter."
        )
    )
    similarity_raw = serializers.FloatField(
        allow_null=True,
        required=False,
        help_text=(
            "Raw cosine similarity in [-1, 1] behind relevance_score, before "
            "clamping; null when the hit was not scored by the semantic leg "
            "(lexical/full-text-only hit or exact-identifier pin). Use it to "
            "calibrate your own threshold. On a Qdrant hybrid query the "
            "underlying score is an RRF fused quantity, so it is not a cosine "
            "similarity there (see the response description)."
        ),
    )
    workspace_id = serializers.CharField(allow_blank=True)
    status = serializers.CharField(
        allow_blank=True,
        help_text=(
            "Projected workflow status of the hit ('outdated' when the backing "
            "artifact is soft-deleted). Empty for types without a workflow "
            "state, except TraceLink, which reports 'outdated' when an enforced "
            "endpoint is outdated."
        ),
    )
    outdated = serializers.BooleanField(
        help_text=(
            "True when the backing artifact is soft-deleted. Such hits are "
            "excluded unless the request passes include_outdated=true."
        )
    )
    explain = serializers.DictField(
        required=False,
        allow_null=True,
        help_text=(
            "Additive score explainability (#2739): per-pass components "
            "(semantic cosine/distance, fulltext ts_rank, lexical tier/match, "
            "RRF fusion contributions, pin)."
        ),
    )



class _SearchResponseSerializer(serializers.Serializer):
    """The ``/api/v1/search/`` response contract (T-A2-7, OpenAPI DoD).

    ``vector_backend``/``degraded``/``degraded_reason`` are additive: a
    Qdrant outage answers HTTP 200 with ``vector_backend="pgvector"`` and
    ``degraded=true``, never a 500. A failing cross-type semantic leg answers
    200 with ``degraded=true`` and ``degraded_reason="cross_type_query_failed"``
    while ``vector_backend`` keeps naming the backend that served the other
    legs.

    ``relevance_score`` is an absolute similarity in [0, 1] (issue #2260), not
    a rank position: the RRF fused score that orders a hybrid result is internal
    to the service and never published. ``similarity_raw`` publishes the
    unclamped cosine value where one exists, so a client can calibrate its own
    threshold. On pgvector every value derives from a cosine similarity; on a
    Qdrant **hybrid** query the semantic leg's underlying score is still an RRF
    fused quantity (see ``application.vector_port``), which is why the default
    floor reliably empties a nonsense query there while the exact number stays
    backend-dependent.
    """

    results = _SearchHitSerializer(many=True)
    total_count = serializers.IntegerField()
    page = serializers.IntegerField()
    limit = serializers.IntegerField()
    query = serializers.CharField()
    mode = serializers.CharField()
    #: Issue #2103: the pass that actually served the request (may differ from
    #: the requested ``mode`` when no semantic leg could run).
    mode_used = serializers.CharField()
    vector_backend = serializers.CharField()
    degraded = serializers.BooleanField()
    degraded_reason = serializers.CharField(allow_blank=True)
    # Issues #2724/#2738: index completeness/partial-coverage contract.
    partial_index = serializers.BooleanField(
        allow_null=True, required=False,
        help_text="True when the served index is known to be partially populated.",
    )
    index_complete = serializers.BooleanField(allow_null=True, required=False)
    sparse_ready = serializers.CharField(
        required=False, allow_null=True,
        help_text="'true' | 'false' | 'unknown' (legacy string wire token).",
    )
    index_coverage = serializers.DictField(required=False)
    # Issue #18: present only when the caller asked for include_summary=true.
    ai_summary = serializers.CharField(allow_null=True, required=False)
    summary_degraded = serializers.BooleanField(required=False)
    # #2739/#2741 additive fields.
    no_reliable_match = serializers.BooleanField(required=False)
    min_score_applied = serializers.FloatField(required=False, allow_null=True)
    score_scale = serializers.CharField(required=False)
    facets = serializers.DictField(required=False)
    applied_filters = serializers.DictField(required=False)



class _SavedSearchSerializer(serializers.Serializer):
    """Saved artifact search row (#2741)."""

    id = serializers.CharField()
    workspace_id = serializers.CharField()
    owner_id = serializers.CharField()
    name = serializers.CharField()
    params = serializers.DictField()
    visibility = serializers.CharField()
    item_type = serializers.CharField()
    created_at = serializers.DateTimeField(allow_null=True)
    modified_at = serializers.DateTimeField(allow_null=True)


class _SavedSearchListSerializer(serializers.Serializer):
    """List envelope for GET /api/v1/search/saved/ (#2741)."""

    results = _SavedSearchSerializer(many=True)
    total_count = serializers.IntegerField()


class _SavedSearchCreateSerializer(serializers.Serializer):
    """Request body for POST /api/v1/search/saved/ (#2741)."""

    workspace_id = serializers.UUIDField()
    name = serializers.CharField(max_length=255)
    params = serializers.DictField(required=False, default=dict)
    visibility = serializers.ChoiceField(
        choices=["private", "workspace"], required=False, default="private"
    )


class SearchViewSet(viewsets.ViewSet):
    """ViewSet for full-text search.

    Delegates to SearchService (COMP-AS-010, ADR-01).
    No business logic in this class (REQ-L3-RA001-004).

    GET /api/v1/search/?q=<query>&workspace_id=<id>[&type=Requirement&page=1&limit=20]
    """

    # #447: the schema documented zero parameters for this endpoint, so a
    # generated client had no way to learn that ``q`` and ``workspace_id`` are
    # both mandatory — it would emit a bare GET and get a 400 back.
    @extend_schema(
        summary="Full-text search across artifacts",
        parameters=[
            OpenApiParameter(
                name="q",
                type=str,
                location=OpenApiParameter.QUERY,
                required=True,
                description=(
                    "Search query. Required and must be non-empty; a blank "
                    "value returns 400 rather than an empty result set."
                ),
            ),
            OpenApiParameter(
                name="workspace_id",
                type=str,
                location=OpenApiParameter.QUERY,
                required=True,
                description="Workspace UUID to search in.",
            ),
            OpenApiParameter(
                name="type",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                many=True,
                description=(
                    "Artifact type filter (Requirement | ArchitectureElement | "
                    "TestCase). May be repeated."
                ),
            ),
            OpenApiParameter(
                name="page",
                type=int,
                location=OpenApiParameter.QUERY,
                required=False,
                default=1,
                description="Page number.",
            ),
            OpenApiParameter(
                name="limit",
                type=int,
                location=OpenApiParameter.QUERY,
                required=False,
                default=20,
                description="Page size (max 100).",
            ),
            OpenApiParameter(
                name="mode",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                default="hybrid",
                enum=["hybrid", "keyword", "vector"],
                description=(
                    "Search mode: hybrid (default), keyword (full-text + "
                    "lexical, no embedding call) or vector (semantic only). "
                    "An unknown value answers 400."
                ),
            ),
            OpenApiParameter(
                name="min_score",
                type=float,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Relevance floor in [0, 1]. Omitted (the default) applies "
                    "the server's semantic floor (configurable via "
                    "SEARCH_DEFAULT_MIN_SCORE, built-in 0.35) so a nonsense "
                    "query returns an honest empty list; pass 0 to disable "
                    "filtering. Hits below the floor are dropped before "
                    "total_count and pagination, and total_count counts only "
                    "the survivors. relevance_score is an absolute similarity "
                    "(issue #2260), so the floor is a real relevance filter. "
                    "An out-of-range or non-numeric value answers 400."
                ),
            ),
            OpenApiParameter(name="status", type=str, location=OpenApiParameter.QUERY, required=False, description="Optional workflow status filter (repeatable or comma-separated)."),
            OpenApiParameter(name="owner_id", type=str, location=OpenApiParameter.QUERY, required=False, description="Optional owner/reporter UUID filter."),
            OpenApiParameter(name="created_after", type=str, location=OpenApiParameter.QUERY, required=False, description="Optional ISO datetime lower bound for creation time."),
            OpenApiParameter(name="created_before", type=str, location=OpenApiParameter.QUERY, required=False, description="Optional ISO datetime upper bound for creation time."),
            OpenApiParameter(name="modified_after", type=str, location=OpenApiParameter.QUERY, required=False, description="Optional ISO datetime lower bound for modified time."),
            OpenApiParameter(name="modified_before", type=str, location=OpenApiParameter.QUERY, required=False, description="Optional ISO datetime upper bound for modified time."),
            OpenApiParameter(name="has_links", type=bool, location=OpenApiParameter.QUERY, required=False, description="Optional trace-link presence filter (true/false)."),
            OpenApiParameter(
                name="include_summary",
                type=bool,
                location=OpenApiParameter.QUERY,
                required=False,
                default=False,
                description=(
                    "Default false. When true the response gains ai_summary "
                    "(string or null) and summary_degraded (bool). Triggers "
                    "one LLM call per request; a provider failure degrades "
                    "instead of failing the search."
                ),
            ),
            OpenApiParameter(
                name="include_outdated",
                type=bool,
                location=OpenApiParameter.QUERY,
                required=False,
                default=False,
                description=(
                    "Default false. Outdated (soft-deleted) artifacts are "
                    "excluded from results and total_count. Set true to "
                    "include them; such hits carry status='outdated' and "
                    "outdated=true."
                ),
            ),
            OpenApiParameter(
                name="include_deleted",
                type=bool,
                location=OpenApiParameter.QUERY,
                required=False,
                default=False,
                deprecated=True,
                description=(
                    "Deprecated alias of include_outdated; supported through "
                    "1.11.0."
                ),
            ),
        ],
        responses={200: _SearchResponseSerializer},
    )
    def list(self, request: Request, **kwargs: Any) -> Response:
        """GET /api/v1/search/ — full-text search.

        Query params:
          q             — search query (required)
          workspace_id  — workspace UUID (required)
          type          — optional type filter (Requirement|ArchitectureElement|TestCase)
                          may be repeated
          page          — page number (default 1)
          limit         — page size (default 20, max 100)
          mode          — hybrid (default) | keyword | vector
          min_score     — relevance floor in [0, 1]. Omitted applies the
                          server's semantic floor (SEARCH_DEFAULT_MIN_SCORE,
                          built-in 0.35); pass 0 for no floor. Hits below it
                          are dropped before total_count and pagination
                          (issues #1170, #2260)
          include_summary — opt-in AI summary of the returned hits (default false)
          include_outdated — include outdated (soft-deleted) hits (default false)
          include_deleted — deprecated alias of include_outdated, supported
                            through 1.11.0

        Outdated hits are excluded by default (P6 / D13); with
        ``include_outdated=true`` they are returned and carry ``status``
        (projected workflow status, ``"outdated"`` here) and ``outdated`` (bool).
        An unparseable value on either spelling answers 400.

        The response always carries ``vector_backend``, ``degraded`` and
        ``degraded_reason`` (T-A2-7). A Qdrant outage degrades to pgvector and
        answers 200 with ``degraded=true`` — never a 500. A failing cross-type
        semantic leg also answers 200, with
        ``degraded_reason="cross_type_query_failed"``, and the results are then
        partial (the other passes still ran).

        Since issue #2103 the response also echoes ``mode`` (as requested) and
        ``mode_used`` (the pass that actually served it — ``"keyword"`` when no
        semantic leg could run), and ``min_score`` filters hits like the
        service-level parameter does.
        """
        lang = detect_lang(request)

        workspace_id, error = parse_workspace_id(
            request.query_params.get("workspace_id"), lang
        )
        if error is not None:
            return error

        # Issue #460 finding 3: a missing/blank ``q`` used to answer 200 with
        # an empty result set. That silently swallowed the common client bug
        # of sending the wrong parameter name (``?search=`` instead of ``?q=``,
        # as the sibling list endpoints use) — the caller saw "no matches"
        # for a query the server never ran. ``q`` is documented as required,
        # so the honest answer is 400.
        #
        # BREAKING for any caller that relied on the empty-200; the two
        # in-repo callers (frontend/src/api/search.ts via SidebarNavigation
        # and ImpactView) both guard on ``query.trim()`` and never send one.
        # Deliberately scoped to ``q`` alone: rejecting *every* unknown query
        # parameter API-wide would break far more callers than it helps.
        query, error = require_non_empty_param(
            request.query_params.get("q"), lang, name="q"
        )
        if error is not None:
            return error

        # Parse type filter (may be repeated)
        type_filter = request.query_params.getlist("type") or None
        mode = (request.query_params.get("mode") or "hybrid").strip().lower()
        status_filter = request.query_params.getlist("status") or None
        if status_filter and len(status_filter) == 1 and "," in status_filter[0]:
            status_filter = [s.strip() for s in status_filter[0].split(",") if s.strip()]
        owner_id = (request.query_params.get("owner_id") or "").strip() or None
        created_after = (request.query_params.get("created_after") or "").strip() or None
        created_before = (request.query_params.get("created_before") or "").strip() or None
        modified_after = (request.query_params.get("modified_after") or "").strip() or None
        modified_before = (request.query_params.get("modified_before") or "").strip() or None
        has_links_raw = request.query_params.get("has_links")
        has_links = None
        if has_links_raw is not None and str(has_links_raw).strip() != "":
            try:
                has_links = bool(parse_bool_param(request.query_params, "has_links", default=False))
            except ValueError as exc:
                return Response(
                    build_error_response("VALIDATION_ERROR", lang, message=str(exc)),
                    status=status.HTTP_400_BAD_REQUEST,
                )
        # Issues #2103, #2260: optional relevance floor. Parsed and validated
        # here (not silently coerced to the default) so a typo'd value answers
        # 400 instead of the search running without the floor the caller
        # believed it had set. The chained comparison also rejects nan/inf.
        # An ABSENT parameter is forwarded as ``None`` so the service applies
        # its configured semantic floor; ``min_score=0`` explicitly disables
        # filtering.
        raw_min_score = request.query_params.get("min_score")
        min_score: float | None = None
        if raw_min_score is not None and raw_min_score.strip():
            try:
                min_score = float(raw_min_score.strip())
            except ValueError:
                return Response(
                    build_error_response(
                        "VALIDATION_ERROR",
                        lang,
                        message="min_score must be a number in [0, 1]",
                    ),
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if not 0.0 <= min_score <= 1.0:
                return Response(
                    build_error_response(
                        "VALIDATION_ERROR",
                        lang,
                        message="min_score must be in [0, 1]",
                    ),
                    status=status.HTTP_400_BAD_REQUEST,
                )
        # P6 / D13: an unparseable include_outdated/include_deleted value must
        # answer 400 instead of silently collapsing into "false".
        error = validate_include_flag(request, lang)
        if error is not None:
            return error
        include_outdated = parse_include_outdated(request.query_params)

        # Issue #18 (scope A): optional AI summary of the returned hits.
        try:
            include_summary = bool(
                parse_bool_param(request.query_params, "include_summary", default=False)
            )
        except ValueError as exc:
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message=str(exc)),
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Parse pagination. ``page`` goes through the shared parser, so a value
        # that cannot be a page number answers the same 400 VALIDATION_ERROR
        # with a ``page`` entry in ``error.details`` as every
        # ``StandardPagination`` endpoint — instead of only the details-less
        # ValidationError the service raised for ``page < 1``.
        try:
            page = parse_page(request.query_params.get("page", 1))
        except ValueError as exc:
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    details=[{"field": "page", "errors": [str(exc)]}],
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            limit = int(request.query_params.get("limit", "20"))
        except (TypeError, ValueError):
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    details=[
                        {"field": "limit", "errors": ["must be an integer."]}
                    ],
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            ctx = get_auth_context(request)
            result = SearchService().search(
                query=query,
                ctx=ctx,
                workspace_id=workspace_id,
                type_filter=type_filter,
                page=page,
                limit=limit,
                mode=mode,
                min_score=min_score,
                include_outdated=include_outdated,
                status_filter=status_filter,
                owner_id=owner_id,
                created_after=created_after,
                created_before=created_before,
                modified_after=modified_after,
                modified_before=modified_before,
                has_links=has_links,
            )
        except (ValidationError, NotFoundError, PermissionDeniedError) as exc:
            return _service_error_response(exc, lang)
        except Exception as exc:  # noqa: BLE001 — map any service error uniformly
            return _service_error_response(exc, lang)

        # Serialize SearchHit dataclasses to dicts
        serialized_hits = [
            {
                "id": hit.id,
                "artifact_type": hit.artifact_type,
                "title": hit.title,
                "description": hit.description,
                "relevance_score": hit.relevance_score,
                # Issue #2260: additive, unclamped cosine similarity for
                # client-side threshold calibration; null where no semantic
                # leg scored the hit.
                "similarity_raw": hit.similarity_raw,
                "workspace_id": hit.workspace_id,
                "status": hit.status,
                "outdated": hit.outdated,
                # #2739: additive explain/score breakdown.
                "explain": hit.explain,
                "score_breakdown": hit.explain,
            }
            for hit in result.results
        ]
        payload: dict[str, Any] = {
            "results": serialized_hits,
            "total_count": result.total_count,
            "page": result.page,
            "limit": result.limit,
            "query": result.query,
            "mode": mode,
            # Issue #2103: the pass that actually served the request.
            "mode_used": getattr(result, "mode_used", mode),
            # T-A2-7: additive contract; a Qdrant outage still answers 200.
            "vector_backend": result.vector_backend,
            "degraded": result.degraded,
            "degraded_reason": result.degraded_reason,
            # #2727 / #2730: additive shared retrieval relevance contract.
            "no_reliable_match": getattr(result, "no_reliable_match", result.total_count == 0),
            "min_score_applied": getattr(result, "min_score_applied", None),
            "score_scale": getattr(result, "score_scale", "cosine_similarity"),
            # #2741: additive faceted search metadata.
            "facets": getattr(result, "facets", {}),
            "applied_filters": getattr(result, "applied_filters", {}),
            # #2724/#2738: index coverage fields are added by the neutral
            # completeness signal below (partial_index/index_complete/
            # sparse_ready/index_coverage), consistently for every backend.
            "partial_index": getattr(result, "partial_index", False),
            "index_complete": True,
        }
        try:
            from application.artifact_index_completeness import (
                search_index_signal,
            )

            coverage_signal = search_index_signal(
                served_backend=getattr(result, "vector_backend", "pgvector"),
                tenant_id=getattr(ctx, "tenant_id", None),
                workspace_id=workspace_id,
                request_partial=getattr(result, "partial_index", False),
                request_degraded=getattr(result, "degraded", False),
                request_degraded_reason=getattr(result, "degraded_reason", ""),
            )
            payload.update(coverage_signal)
        except Exception:  # noqa: BLE001 - search must never fail on a probe
            logger.debug("search index coverage signal failed", exc_info=True)
            try:
                from application.artifact_index_completeness import (
                    unknown_search_index_signal,
                )

                payload.update(
                    unknown_search_index_signal(
                        served_backend=getattr(result, "vector_backend", "pgvector"),
                        request_degraded=getattr(result, "degraded", False),
                        request_degraded_reason=getattr(
                            result, "degraded_reason", ""
                        ),
                    )
                )
            except Exception:  # noqa: BLE001 - keep search response stable
                payload.update(
                    {
                        "partial_index": None,
                        "index_complete": None,
                        "sparse_ready": "unknown",
                        "index_coverage": {
                            "backend": getattr(result, "vector_backend", "pgvector"),
                            "applicable": False,
                            "complete": None,
                        },
                    }
                )
        if include_summary:
            # Issue #18: opt-in only; a provider failure degrades instead of
            # failing the search (ai_summary=None, summary_degraded=True).
            from application.search_summary_service import SearchSummaryService

            summary = SearchSummaryService().summarize(
                query=query, hits=result.results, ctx=ctx
            )
            payload["ai_summary"] = summary.text
            payload["summary_degraded"] = summary.degraded
        return Response(payload)

    @extend_schema(
        summary="Find similar/duplicate artifacts",
        request={
            "application/json": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "format": "uuid"},
                    "artifact_id": {"type": "string", "format": "uuid", "description": "Existing artifact to compare (edit flow)."},
                    "exclude_artifact_id": {"type": "string", "format": "uuid", "description": "Artifact id to exclude from results."},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "query_text": {"type": "string", "description": "Free-form text to compare (alternative to title/description)."},
                    "artifact_type": {"type": "string"},
                    "limit": {"type": "integer", "default": 10},
                    "min_score": {"type": "number", "default": 0.35},
                    "duplicate_threshold": {"type": "number", "default": 0.85},
                    "include_memory": {"type": "boolean", "default": True},
                },
                "required": ["workspace_id"],
            }
        },
        responses={200: _SearchResponseSerializer},
    )
    @action(detail=False, methods=["post"], url_path="similar")
    def similar(self, request: Request, **kwargs: Any) -> Response:
        """POST /api/v1/search/similar/ — duplicate/related candidate lookup (#2740/#2746)."""
        lang = detect_lang(request)
        workspace_id, error = parse_workspace_id(request.data.get("workspace_id"), lang)
        if error is not None:
            return error

        title = str(request.data.get("title") or "").strip()
        description = str(request.data.get("description") or "").strip()
        query_text = str(request.data.get("query_text") or "").strip()
        artifact_type = request.data.get("artifact_type")
        artifact_id = request.data.get("artifact_id")
        exclude_artifact_id = request.data.get("exclude_artifact_id")
        if not any([title, description, query_text, artifact_id]):
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    message="Provide title/description/query_text or artifact_id.",
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        raw_limit = request.data.get("limit", 10)
        if isinstance(raw_limit, bool):
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    message="limit must be an integer between 1 and 50.",
                    details={"field": "limit"},
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            if isinstance(raw_limit, float):
                if not raw_limit.is_integer():
                    raise ValueError("non-integer float")
                limit = int(raw_limit)
            elif isinstance(raw_limit, int):
                limit = raw_limit
            elif isinstance(raw_limit, str):
                s = raw_limit.strip()
                if not s or not re.fullmatch(r'[+-]?\d+', s):
                    raise ValueError("not integer string")
                limit = int(s)
            else:
                raise ValueError("bad type")
        except (TypeError, ValueError):
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    message="limit must be an integer between 1 and 50.",
                    details={"field": "limit"},
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        if limit < 1 or limit > 50:
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    message="limit must be between 1 and 50.",
                    details={"field": "limit"},
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        def _parse_score(name: str, raw: Any, default: float) -> tuple[float | None, Response | None]:
            try:
                value = float(raw)
            except (TypeError, ValueError):
                return None, Response(
                    build_error_response(
                        "VALIDATION_ERROR",
                        lang,
                        message=f"{name} must be a number between 0 and 1.",
                        details={"field": name},
                    ),
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if not 0.0 <= value <= 1.0:
                return None, Response(
                    build_error_response(
                        "VALIDATION_ERROR",
                        lang,
                        message=f"{name} must be between 0 and 1.",
                        details={"field": name},
                    ),
                    status=status.HTTP_400_BAD_REQUEST,
                )
            return value, None

        min_score, err = _parse_score("min_score", request.data.get("min_score", 0.35), 0.35)
        if err is not None:
            return err
        duplicate_threshold, err = _parse_score(
            "duplicate_threshold", request.data.get("duplicate_threshold", 0.85), 0.85
        )
        if err is not None:
            return err

        include_memory = request.data.get("include_memory", True)
        if isinstance(include_memory, str):
            include_memory = include_memory.strip().lower() in {"1", "true", "yes", "on"}
        include_memory = bool(include_memory)

        from application.similar_artifact_service import SimilarArtifactService

        try:
            ctx = get_auth_context(request)
            result = SimilarArtifactService().find_similar(
                ctx=ctx,
                workspace_id=workspace_id,
                artifact_type=artifact_type,
                query_text=query_text or None,
                title=title or None,
                description=description or None,
                artifact_id=artifact_id,
                exclude_artifact_id=exclude_artifact_id,
                min_score=min_score,
                duplicate_threshold=duplicate_threshold,
                limit=limit,
                include_memory=include_memory,
            )
        except (ValidationError, NotFoundError, PermissionDeniedError) as exc:
            return _service_error_response(exc, lang)
        except Exception as exc:  # noqa: BLE001
            return _service_error_response(exc, lang)

        serialized_hits = [
            {
                "id": hit.id,
                "artifact_id": hit.artifact_id,
                "artifact_type": hit.artifact_type,
                "title": hit.title,
                "description": hit.description,
                "relevance_score": hit.relevance_score,
                "similarity_raw": hit.similarity_raw,
                "workspace_id": hit.workspace_id,
                "uid": hit.uid,
                "status": "",
                "outdated": False,
                "is_possible_duplicate": hit.is_possible_duplicate,
                "explain": hit.explain,
            }
            for hit in result.results
        ]
        return Response(
            {
                "results": serialized_hits,
                "total_count": result.total_count,
                "page": 1,
                "limit": limit,
                "query": query_text or f"{title} {description}".strip(),
                "mode": "vector",
                "mode_used": "vector",
                "vector_backend": result.vector_backend,
                "degraded": result.degraded,
                "degraded_reason": result.degraded_reason,
                "no_reliable_match": result.no_reliable_match,
                "min_score_applied": result.min_score_applied,
                "duplicate_threshold": result.duplicate_threshold,
                "related_memory": result.related_memory,
            }
        )
    @extend_schema(
        methods=["GET"],
        operation_id="search_saved_list",
        summary="List saved artifact searches",
        responses={200: _SavedSearchListSerializer},
    )
    @extend_schema(
        methods=["POST"],
        operation_id="search_saved_create",
        summary="Create a saved artifact search",
        request=_SavedSearchCreateSerializer,
        responses={201: _SavedSearchSerializer},
    )
    @action(detail=False, methods=["get", "post"], url_path="saved")
    def saved(self, request: Request, **kwargs: Any) -> Response:
        """GET/POST /api/v1/search/saved/ - minimal saved-search capability (#2741)."""
        from application.saved_search_service import SavedSearchService

        lang = detect_lang(request)
        if request.method.lower() == "get":
            workspace_id, error = parse_workspace_id(request.query_params.get("workspace_id"), lang)
            if error is not None:
                return error
            try:
                ctx = get_auth_context(request)
                items = SavedSearchService().list(ctx=ctx, workspace_id=workspace_id)
            except (ValidationError, NotFoundError, PermissionDeniedError) as exc:
                return _service_error_response(exc, lang)
            except Exception as exc:  # noqa: BLE001
                return _service_error_response(exc, lang)
            return Response({"results": items, "total_count": len(items)})

        workspace_id, error = parse_workspace_id(request.data.get("workspace_id"), lang)
        if error is not None:
            return error
        name = request.data.get("name")
        if not isinstance(name, str) or not name.strip():
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message="name is required.", details={"field": "name"}),
                status=status.HTTP_400_BAD_REQUEST,
            )
        params = request.data.get("params") or {}
        if not isinstance(params, dict):
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message="params must be an object.", details={"field": "params"}),
                status=status.HTTP_400_BAD_REQUEST,
            )
        visibility = request.data.get("visibility", "private")
        if not isinstance(visibility, str):
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message="visibility must be a string.", details={"field": "visibility"}),
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            ctx = get_auth_context(request)
            item = SavedSearchService().create(
                ctx=ctx,
                workspace_id=workspace_id,
                name=name,
                params=params,
                visibility=visibility,
            )
        except (ValidationError, NotFoundError, PermissionDeniedError) as exc:
            return _service_error_response(exc, lang)
        except Exception as exc:  # noqa: BLE001
            return _service_error_response(exc, lang)
        return Response(item, status=status.HTTP_201_CREATED)

    @extend_schema(
        methods=["GET"],
        operation_id="search_saved_detail",
        summary="Get a saved artifact search",
        responses={200: _SavedSearchSerializer},
    )
    @extend_schema(
        methods=["DELETE"],
        operation_id="search_saved_delete",
        summary="Delete a saved artifact search",
        responses={204: OpenApiResponse(description="Saved search deleted.")},
    )
    @action(detail=False, methods=["get", "delete"], url_path=r"saved/(?P<saved_id>[^/]+)")
    def saved_detail(self, request: Request, saved_id: str | None = None, **kwargs: Any) -> Response:
        """GET/DELETE /api/v1/search/saved/{id}/ - saved-search detail (#2741)."""
        from application.saved_search_service import SavedSearchService

        lang = detect_lang(request)
        source = request.query_params if request.method.lower() == "get" else request.data
        workspace_id, error = parse_workspace_id(source.get("workspace_id"), lang)
        if error is not None and request.method.lower() == "delete":
            workspace_id, error = parse_workspace_id(request.query_params.get("workspace_id"), lang)
        if error is not None:
            return error
        try:
            saved_uuid = UUID(str(saved_id))
        except Exception:
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message="saved_id must be a valid UUID.", details={"field": "saved_id"}),
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            ctx = get_auth_context(request)
            svc = SavedSearchService()
            if request.method.lower() == "delete":
                svc.delete(ctx=ctx, workspace_id=workspace_id, search_id=saved_uuid)
                return Response(status=status.HTTP_204_NO_CONTENT)
            item = svc.get(ctx=ctx, workspace_id=workspace_id, search_id=saved_uuid)
        except (ValidationError, NotFoundError, PermissionDeniedError) as exc:
            return _service_error_response(exc, lang)
        except Exception as exc:  # noqa: BLE001
            return _service_error_response(exc, lang)
        return Response(item)




# ---------------------------------------------------------------------------
# CsvImportView — COMP-AS-009 REST facade (REQ-L0-013, REQ-L2-AS-014)
# ---------------------------------------------------------------------------


def _apply_import_deprecation_headers(response: Response) -> Response:
    """Mark a legacy import-contract response as deprecated (ADR-014 §5).

    The **legacy** (``IMPORT_CONTRACT_V2=false``) response is the deprecated
    side of the 3-phase window — it is removed in phase 3 — so it advertises
    ``Deprecation: true`` and the ``Sunset`` HTTP-date. The boolean ``true`` is
    the earlier IETF draft syntax (``draft-ietf-httpapi-deprecation-header``):
    RFC 9745 later defined ``Deprecation`` as an HTTP-date, but ``true`` is kept
    here for consistency with the rest of the API (ADR-014 §5). The v2
    responses are the replacement and are deliberately *not* marked. Same
    response-mutation pattern as ``HealthAliasView`` (ADR-010 §3); the sunset
    date is the ADR frontmatter value, formatted via the shared helper rather
    than duplicated as a literal.
    """
    response["Deprecation"] = "true"
    response["Sunset"] = sunset_header_value(
        getattr(settings, "IMPORT_CONTRACT_SUNSET", "2026-12-31")
    )
    return response



def _idempotency_conflict_response(
    conflict: IdempotencyConflict, lang: str
) -> Response:
    """Map an :class:`IdempotencyConflict` to 409 + stable cause code."""
    resp = Response(
        build_error_response(conflict.code, lang, message=str(conflict)),
        status=status.HTTP_409_CONFLICT,
    )
    if conflict.retry_after is not None:
        resp["Retry-After"] = str(conflict.retry_after)
    return resp



def _begin_import_idempotency(
    request: Request,
    ctx: Any,
    lang: str,
    raw_body: bytes,
    endpoint: str,
    fingerprint_extra: str,
) -> tuple[str | None, str | None, Response | None]:
    """Validate the optional Idempotency-Key and open its claim (ADR-014 §3).

    Returns ``(key, fingerprint, None)`` when the request may proceed, and
    ``(None, None, response)`` with the response to return instead: 400 for a
    malformed key, 409 ``IdempotencyConflict`` for a reused/in-flight key, or
    the cached replay for a completed key (``idempotent_replay: true`` at the
    stored status). Without the header no claim is opened — all three values
    stay ``None``.
    """
    raw_key = request.headers.get("Idempotency-Key")
    if raw_key is None:
        return None, None, None
    idem_key = raw_key
    if not idem_key or len(idem_key) > 255:
        return (
            None,
            None,
            Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    message="Idempotency-Key must contain 1 to 255 characters.",
                ),
                status=status.HTTP_400_BAD_REQUEST,
            ),
        )
    fingerprint = compute_fingerprint(
        method="POST",
        path=request.path,
        payload=raw_body,
        extra=fingerprint_extra,
    )
    try:
        cached = begin_idempotency_key(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            endpoint=endpoint,
            key=idem_key,
            fingerprint=fingerprint,
        )
    except IdempotencyConflict as conflict:
        return None, None, _idempotency_conflict_response(conflict, lang)
    if cached is not None:
        body = dict(cached.body or {})
        body["idempotent_replay"] = True
        return None, None, Response(body, status=cached.status_code)
    return idem_key, fingerprint, None



def _finalize_import_idempotency(
    ctx: Any,
    endpoint: str,
    idem_key: str | None,
    fingerprint: str | None,
    success: bool,
    http_status: int,
    body: dict[str, Any],
) -> None:
    """Cache a terminal import reply or release its claim (ADR-014 §3).

    Only terminal successes are replayable; every other outcome aborts the
    claim so the client can retry with the same key.
    """
    if not idem_key:
        return
    if success:
        finalize_idempotency_success(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            endpoint=endpoint,
            key=idem_key,
            fingerprint=fingerprint,
            status_code=http_status,
            body=body,
        )
    else:
        abort_idempotency_key(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            endpoint=endpoint,
            key=idem_key,
            fingerprint=fingerprint or "",
        )



def _abort_import_idempotency(
    ctx: Any,
    endpoint: str,
    idem_key: str | None,
    fingerprint: str | None = None,
) -> None:
    """Release a failed import's idempotency claim (ADR-014 §3)."""
    if idem_key:
        abort_idempotency_key(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            endpoint=endpoint,
            key=idem_key,
            fingerprint=fingerprint or "",
        )



class CsvImportView(APIView):
    """POST /api/v1/workspaces/{id}/import/csv/ — Bulk CSV import.

    REQ-L0-013: Effiziente Übernahme bestehender Anforderungsdaten.
    REQ-L2-AS-014: CSV Bulk Import (ApplicationService layer).
    REQ-L2-RF-016: Frontend CSV import UI.

    Body: multipart/form-data with:
        - ``file``: CSV file (RFC 4180, UTF-8, optional UTF-8 BOM).
        - ``entity_type``: "Requirement" | "ArchitectureElement" | "TestCase"

    Headers (contract v2 only, ADR-014 §3):
        - ``Idempotency-Key`` (optional, opaque, ≤ 255 chars): a replay of the
          same payload returns the cached body with ``idempotent_replay: true``
          and the same status; a different payload on the same key is 409
          ``IDEMPOTENCY_KEY_REUSED``.

    Returns:
        Contract v2 (ADR-014 §2, default): 201 when ``succeeded > 0`` and
        nothing failed, 200 for a purely-skipped (duplicate-only) import, 207
        for a partial success and 422 when every row failed.

        Legacy (``IMPORT_CONTRACT_V2=false``): 201 on success, 400 on
        validation failure — the pre-ADR response shape, plus ``Deprecation``
        and ``Sunset`` headers marking that path as deprecated (ADR-014 §5).
        ADR-014 §5 / issue #1178: the legacy body additionally carries a
        ``skipped`` list (row, identifier, kind, status, cause) for the rows the
        natural-key dedupe skipped. The key is additive — no pre-existing key
        was renamed or removed.
    """

    _VALID_ENTITY_TYPES = {"Requirement", "ArchitectureElement", "TestCase"}
    _IDEMPOTENCY_ENDPOINT = "workspace-csv-import"

    def _parse_csv_upload(
        self, request: Request, lang: str
    ) -> tuple[str | None, str | None, bytes | None, Response | None]:
        """Validate ``entity_type``/file and decode the CSV payload.

        Returns ``(entity_type, csv_text, raw_body, None)`` on success, or
        ``(None, None, None, response)`` with the first request-level 400
        (ADR-014 §2). The raw bytes are returned besides the decoded text
        because they feed the idempotency fingerprint.
        """

        def _reject(message: str) -> tuple[str | None, str | None, bytes | None, Response | None]:
            return (
                None,
                None,
                None,
                Response(
                    build_error_response("VALIDATION_ERROR", lang, message=message),
                    status=status.HTTP_400_BAD_REQUEST,
                ),
            )

        entity_type = request.data.get("entity_type")
        if not entity_type:
            return _reject(
                "entity_type is required. Allowed: Requirement, ArchitectureElement, TestCase"
            )
        if entity_type not in self._VALID_ENTITY_TYPES:
            return _reject(
                f"Unsupported entity_type '{entity_type}'. Allowed: {sorted(self._VALID_ENTITY_TYPES)}"
            )

        uploaded_file = request.FILES.get("file")
        if not uploaded_file:
            return _reject(
                "No CSV file uploaded. Provide a 'file' field in multipart/form-data."
            )

        # SEC-03: reject before reading the body into memory.
        if uploaded_file.size is not None and uploaded_file.size > _MAX_IMPORT_BYTES:
            return _reject(
                f"CSV file is too large ({uploaded_file.size} bytes). "
                f"The limit is {_MAX_IMPORT_BYTES} bytes."
            )

        # ADR-014 §2: read the raw bytes once; they also feed the idempotency
        # fingerprint. Unreadable/0-byte bodies are request-level 400.
        try:
            raw_body = uploaded_file.read()
        except Exception:
            logger.exception("CsvImportView: failed to read uploaded file")
            return _reject("CSV file could not be read.")

        if not raw_body:
            return _reject("CSV file is empty.")

        # Finding 083: decode with ``utf-8-sig`` so an Excel-exported BOM is
        # stripped instead of corrupting the first header cell ("\ufefftitle").
        # ``utf-8-sig`` is identical to ``utf-8`` for a BOM-less file.
        try:
            csv_text = raw_body.decode("utf-8-sig")
        except UnicodeDecodeError:
            return _reject("CSV file must be UTF-8 encoded.")

        if not csv_text.strip():
            return _reject("CSV file is empty.")

        return entity_type, csv_text, raw_body, None

    def _run_csv_import(
        self,
        csv_text: str,
        entity_type: str,
        workspace_id: str,
        ctx: Any,
        lang: str,
        idem_key: str | None,
        *,
        fingerprint: str | None = None,
        dry_run: bool = False,
        conflict_policy: str = "version-guard",
        reconcile_status: bool = False,
    ) -> tuple[Any, Response | None]:
        """Run ImportService.import_csv and map failures to Responses.

        Returns ``(result, None)`` on success and ``(None, response)`` for
        ValidationError (400), NotFoundError/PermissionDeniedError (service
        mapping) and unhandled exceptions (logged, service mapping). Every
        failure releases the open idempotency claim (ADR-014 §3).
        """
        try:
            svc = ImportService()
            return (
                svc.import_csv(
                    csv_text=csv_text,
                    entity_type=entity_type,
                    workspace_id=workspace_id,
                    ctx=ctx,
                    dry_run=dry_run,
                    conflict_policy=conflict_policy,
                    reconcile_status=reconcile_status,
                ),
                None,
            )
        except ValidationError as exc:
            _abort_import_idempotency(
                ctx, self._IDEMPOTENCY_ENDPOINT, idem_key, fingerprint
            )
            return None, Response(
                build_error_response("VALIDATION_ERROR", lang, message=str(exc)),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except (NotFoundError, PermissionDeniedError) as exc:
            _abort_import_idempotency(
                ctx, self._IDEMPOTENCY_ENDPOINT, idem_key, fingerprint
            )
            return None, _service_error_response(exc, lang)
        except Exception as exc:
            _abort_import_idempotency(
                ctx, self._IDEMPOTENCY_ENDPOINT, idem_key, fingerprint
            )
            logger.exception("CsvImportView: unhandled exception")
            return None, _service_error_response(exc, lang)

    @staticmethod
    def _csv_import_status(counts: dict[str, int]) -> int:
        """Map ADR-014 §2 import counts to the contract-v2 HTTP status."""
        if counts["failed"] == 0:
            return (
                status.HTTP_201_CREATED
                if counts["succeeded"] > 0
                else status.HTTP_200_OK
            )
        return (
            status.HTTP_207_MULTI_STATUS
            if counts["succeeded"] > 0
            else status.HTTP_422_UNPROCESSABLE_ENTITY
        )

    @extend_schema(
        # INT-06 finding 078 + #1388/M3: the import reads request.FILES, so the
        # only media type the runtime accepts is multipart/form-data. Declaring
        # the serializer alone let drf-spectacular enumerate every configured
        # parser (JSON and urlencoded too), advertising two request encodings
        # the view answers 400 for. The dict form keys the body by media type,
        # so exactly one encoding is published — schema-only, no parser change.
        request={
            "multipart/form-data": inline_serializer(
                name="CsvImportUpload",
                fields={
                    "file": serializers.FileField(
                        help_text="CSV file (RFC 4180, UTF-8, optional UTF-8 BOM)."
                    ),
                    "entity_type": serializers.CharField(
                        help_text=(
                            "Target entity type: 'Requirement', "
                            "'ArchitectureElement' or 'TestCase'."
                        ),
                    ),
                },
            ),
        },
        # ADR-014 §2 status mapping: 201 all-succeeded, 200 duplicate-only,
        # 207 partial success, 422 every row failed. The concrete code is
        # derived from the row counts, and all four carry the same report.
        responses={
            200: CsvImportReportSerializer,
            201: CsvImportReportSerializer,
            207: CsvImportReportSerializer,
            422: CsvImportReportSerializer,
        },
    )
    def post(self, request: Request, pk: str = None, **kwargs: Any) -> Response:
        """Handle CSV import POST request."""
        lang = detect_lang(request)

        # --- Validate workspace param ---
        if not pk:
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message="Workspace ID is required"),
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            ctx = get_auth_context(request)
        except Exception as exc:  # noqa: BLE001 — map any service error uniformly
            return _service_error_response(exc, lang)

        contract_v2 = bool(getattr(settings, "IMPORT_CONTRACT_V2", False))

        entity_type, csv_text, raw_body, upload_error = self._parse_csv_upload(
            request, lang
        )
        if upload_error is not None:
            return upload_error

        dry_run_raw = request.query_params.get("dry_run", "false")
        dry_run = str(dry_run_raw).strip().lower() in ("1", "true", "yes")
        conflict_policy = request.query_params.get("conflict_policy", "version-guard")
        reconcile_status = str(
            request.query_params.get("reconcile_status", "false")
        ).strip().lower() in ("1", "true", "yes")
        if (conflict_policy != "version-guard" or reconcile_status) and not ctx.has_role("admin"):
            return Response(
                build_error_response(
                    "PERMISSION_DENIED",
                    lang,
                    message="update/reconcile conflict policies require the admin role",
                ),
                status=status.HTTP_403_FORBIDDEN,
            )

        # --- Optional Idempotency-Key (ADR-014 §3, contract v2) ---
        idem_key = None
        fingerprint = None
        if contract_v2:
            idem_key, fingerprint, idem_error = _begin_import_idempotency(
                request,
                ctx,
                lang,
                raw_body=raw_body,
                endpoint=self._IDEMPOTENCY_ENDPOINT,
                fingerprint_extra=(
                    f"entity_type={entity_type};dry_run={dry_run};"
                    f"conflict_policy={conflict_policy};reconcile_status={reconcile_status}"
                ),
            )
            if idem_error is not None:
                return idem_error

        # --- Delegate to ImportService ---
        result, import_error = self._run_csv_import(
            csv_text,
            entity_type,
            pk,
            ctx,
            lang,
            idem_key,
            fingerprint=fingerprint,
            dry_run=dry_run,
            conflict_policy=conflict_policy,
            reconcile_status=reconcile_status,
        )
        if import_error is not None:
            return import_error

        result.request_id = result.request_id or str(uuid.uuid4())

        # --- Legacy response (ADR-014 §5 Phase 1 rollback, default) ---
        if not contract_v2:
            # Issue #1178: ``skipped_count`` counted the outcome but named no
            # cause, so a client on the legacy contract could not tell a
            # skipped duplicate from a dropped row. The skipped rows are added
            # as a NEW key (``skipped``) that reuses the very same item dicts
            # ``result.to_dict()`` hands to contract v2 — one representation,
            # ordered by row number. Purely additive: every pre-existing key
            # keeps its name and meaning, and the HTTP status mapping is
            # untouched.
            skipped_rows = sorted(
                (
                    item
                    for item in result.items
                    if item.get("status") == "skipped"
                ),
                key=lambda item: item.get("row", 0),
            )
            legacy_body = {
                "success": result.success,
                "imported_count": result.imported_count,
                "skipped_count": result.skipped_count,
                "status": result.status,
                "skipped": [dict(item) for item in skipped_rows],
                "errors": [
                    {
                        "row_number": e.row_number,
                        "field": e.field,
                        "message": e.message,
                    }
                    for e in result.errors
                ],
                "warnings": result.warnings,
            }
            http_status = (
                status.HTTP_201_CREATED if result.success else status.HTTP_400_BAD_REQUEST
            )
            return _apply_import_deprecation_headers(
                Response(legacy_body, status=http_status)
            )

        # --- Contract v2 response (ADR-014 §2) ---
        body = result.to_dict()
        http_status = self._csv_import_status(result.counts)

        _finalize_import_idempotency(
            ctx,
            self._IDEMPOTENCY_ENDPOINT,
            idem_key,
            fingerprint,
            result.success,
            http_status,
            body,
        )

        return Response(body, status=http_status)



# ---------------------------------------------------------------------------
# CsvExportView — COMP-AS-008 REST facade (REQ-L3-EXP-002)
# ---------------------------------------------------------------------------


class CsvExportView(APIView):
    """GET /api/v1/workspaces/{id}/export/csv/ — Bulk CSV export.

    REQ-L3-EXP-002: CSV export (ApplicationService layer, COMP-AS-008).
    C7 (frontend-feedback Cluster C): MVP CSV export for Requirement,
    StakeholderNeed, ArchitectureElement — wires the existing ExportService
    (already implemented, previously not exposed via REST) to a workspace-
    scoped endpoint, mirroring CsvImportView above.

    Query params:
        - ``entity_type``: "Requirement" | "StakeholderNeed" | "ArchitectureElement"
          | "TestCase"

    Returns:
        200 with CSV file (Content-Disposition: attachment).
        400 on missing/invalid entity_type.
    """

    _VALID_ENTITY_TYPES = {
        "Requirement",
        "StakeholderNeed",
        "ArchitectureElement",
        "TestCase",
    }

    @extend_schema(
        # #1388/M3: the runtime answers a text/csv attachment, not JSON. The
        # undiscovered serializer used to publish the permissive JSON object,
        # so a generated client parsed the file as JSON. ``entity_type`` is the
        # only query parameter the handler reads.
        parameters=[
            OpenApiParameter(
                name="entity_type",
                type=str,
                location=OpenApiParameter.QUERY,
                required=True,
                description=(
                    "Entity type to export: Requirement, StakeholderNeed, "
                    "ArchitectureElement or TestCase."
                ),
            ),
        ],
        responses={(200, "text/csv"): OpenApiTypes.STR},
    )
    def get(self, request: Request, pk: str = None, **kwargs: Any) -> HttpResponse | Response:
        """Handle CSV export GET request."""
        lang = detect_lang(request)

        if not pk:
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message="Workspace ID is required"),
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            ctx = get_auth_context(request)
        except Exception as exc:  # noqa: BLE001 — map any service error uniformly
            return _service_error_response(exc, lang)

        entity_type = request.query_params.get("entity_type")
        if not entity_type:
            return Response(
                build_error_response(
                    "VALIDATION_ERROR", lang,
                    message=(
                        "entity_type is required. Allowed: "
                        f"{sorted(self._VALID_ENTITY_TYPES)}"
                    ),
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        if entity_type not in self._VALID_ENTITY_TYPES:
            return Response(
                build_error_response(
                    "VALIDATION_ERROR", lang,
                    message=f"Unsupported entity_type '{entity_type}'. Allowed: {sorted(self._VALID_ENTITY_TYPES)}",
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            svc = ExportService()
            result = svc.export_csv(
                entity_type=entity_type,
                workspace_id=pk,
                ctx=ctx,
            )
        except ValidationError as exc:
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message=str(exc)),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except NotFoundError as exc:
            return _service_error_response(exc, lang)
        except PermissionDeniedError as exc:
            return _service_error_response(exc, lang)
        except Exception as exc:
            logger.exception("CsvExportView: unhandled exception")
            return _service_error_response(exc, lang)

        response = HttpResponse(result.content, content_type=result.media_type)
        response["Content-Disposition"] = f'attachment; filename="{result.filename}"'
        return response



# ---------------------------------------------------------------------------
# ReqifExportView — COMP-AS-008 REST facade (REQ-146)
# ---------------------------------------------------------------------------


class ReqifExportView(APIView):
    """GET /api/v1/workspaces/{id}/export/reqif/ — ReqIF 1.2 workspace export.

    REQ-146: Exports the workspace's StakeholderNeeds, Requirements, and
    TraceLinks between them as a ReqIF 1.2 XML document (DOORS/Polarion
    interoperability). Mirrors CsvExportView's RBAC/auth handling; wires
    application.reqif_export_service.ReqifExportService.

    Returns:
        200 with a ReqIF XML document (Content-Disposition: attachment,
        filename "<workspace-slug>.reqif").
        404 if the workspace does not exist in the active tenant.
    """

    @extend_schema(
        # INT-06 finding 078: the export returns an XML document, but the
        # generated schema advertised "No response body" — a generated client
        # could not know the media type. Declare it explicitly.
        responses={
            # drf-spectacular's tuple-key form `(status, media_type)` is the
            # supported way to pin a non-JSON media type (the APIView's default
            # renderer is JSON, so the export was documented as "No response
            # body"). The export genuinely serves application/xml.
            (200, "application/xml"): OpenApiResponse(
                response=OpenApiTypes.BINARY,
                description=(
                    "ReqIF 1.2 XML document "
                    "(Content-Disposition: attachment; filename \"<slug>.reqif\")."
                ),
            ),
            400: OpenApiResponse(
                response=ErrorResponseSerializer,
                description="Workspace ID is required (unreachable via the URL route).",
            ),
            404: OpenApiResponse(
                response=ErrorResponseSerializer,
                description="Workspace not found in the active tenant.",
            ),
        },
        description=(
            "Handle ReqIF export GET request.\n\n"
            "Returns `application/xml` (ReqIF 1.2 document). Errors use the "
            "standard error envelope and carry `request_id` (ADR-014 §1)."
        ),
    )
    def get(self, request: Request, pk: str = None, **kwargs: Any) -> HttpResponse | Response:
        """Handle ReqIF export GET request."""
        lang = detect_lang(request)

        if not pk:
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message="Workspace ID is required"),
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            ctx = get_auth_context(request)
        except Exception as exc:  # noqa: BLE001 — map any service error uniformly
            return _service_error_response(exc, lang)

        try:
            svc = ReqifExportService()
            result = svc.export_reqif(workspace_id=pk, ctx=ctx)
        except NotFoundError as exc:
            return _service_error_response(exc, lang)
        except PermissionDeniedError as exc:
            return _service_error_response(exc, lang)
        except Exception as exc:
            logger.exception("ReqifExportView: unhandled exception")
            return _service_error_response(exc, lang)

        response = HttpResponse(result.content, content_type=result.media_type)
        response["Content-Disposition"] = f'attachment; filename="{result.filename}"'
        return response



# ---------------------------------------------------------------------------
# ReqifImportView — COMP-AS-008b REST facade (REQ-147)
# ---------------------------------------------------------------------------


class ReqifImportView(APIView):
    """POST /api/v1/workspaces/{id}/import/reqif/ — ReqIF 1.2 import.

    REQ-147: Imports a ReqIF 1.2 XML document (DOORS/Polarion
    interoperability) into the workspace's StakeholderNeeds, Requirements,
    and TraceLinks — the inverse of ReqifExportView (REQ-146). Mirrors
    CsvImportView's multipart upload handling and RBAC; wires
    application.reqif_import_service.ReqifImportService.

    Body: multipart/form-data with:
        - ``file``: ReqIF 1.2 XML file (.reqif / .xml, UTF-8).
        - ``entity_type``: optional; if present it must name a known entity
          type, otherwise the request is rejected with 400.

    Query params:
        - ``dry_run``: "true" | "false" (default "false"). When true, the
          whole import pipeline runs and is rolled back — the response
          report reflects what a real import would do without persisting.

    Headers:
        - ``Idempotency-Key`` (optional, opaque, ≤ 255 chars): the first call
          stores a terminal success; a replay returns the same body/status with
          ``idempotent_replay: true``. A different payload on the same key is
          ``409 IDEMPOTENCY_KEY_REUSED``; a concurrent call is ``409
          IDEMPOTENCY_IN_FLIGHT`` + ``Retry-After`` (ADR-014 §3).

    Returns (ADR-014 §2, contract v2):
        200 — ``failed == 0`` (success, with or without write effect; a
              skipped-only document is a success, never a Created).
        207 Multi-Status — ``succeeded > 0 and failed > 0`` (partial success).
        422 — ``failed > 0 and succeeded == 0`` (total object failure) or a
              file-level ``PARSE_ERROR`` (invalid .reqif XML, REQ-L2-RQ-001 AC5).
        400 — request-level: missing/0-byte file, unknown ``entity_type``,
              size limit, unreadable body, overlong ``Idempotency-Key``.
        409 — idempotency key reused / in flight.

    The legacy ``needs``/``requirements``/``relations`` keys stay additive
    during the deprecation window (§5). Set ``IMPORT_CONTRACT_V2=false`` to
    fall back to the pre-ADR response (``success`` always True, HTTP 200); that
    legacy response carries ``Deprecation``/``Sunset`` headers (ADR-014 §5).
    """

    _VALID_ENTITY_TYPES = {
        "Requirement",
        "StakeholderNeed",
        "ArchitectureElement",
        "TestCase",
    }
    #: Types the ReqIF importer actually derives from the file. The other
    #: members of ``_VALID_ENTITY_TYPES`` have no ReqIF path, so accepting them
    #: would be a silent no-op (F10) — they are refused instead.
    _REQIF_ENTITY_TYPES = {"Requirement", "StakeholderNeed"}
    _IDEMPOTENCY_ENDPOINT = "workspace-reqif-import"

    def _parse_reqif_request(
        self, request: Request, lang: str, contract_v2: bool
    ) -> tuple[str | None, bytes | None, Response | None]:
        """Validate the ReqIF upload and decode it.

        ADR-014 §2: unreadable/0-byte/non-UTF-8 bodies are request-level
        400s. Returns ``(reqif_text, raw_body, None)`` on success, or
        ``(None, None, response)`` with the first request-level 400; the raw
        bytes feed the idempotency fingerprint.
        """

        def _reject(message: str) -> tuple[str | None, bytes | None, Response | None]:
            return (
                None,
                None,
                Response(
                    _with_request_id(
                        build_error_response("VALIDATION_ERROR", lang, message=message)
                    ),
                    status=status.HTTP_400_BAD_REQUEST,
                ),
            )

        # ADR-014 §5: entity_type handling belongs to the v2 contract. Under
        # the legacy rollback (IMPORT_CONTRACT_V2=false) the field is ignored
        # exactly as it was before v2, so the rollback is complete.
        if contract_v2:
            # ADR-014 §2: a ReqIF file derives its own entity type, so the
            # field is accepted only for compatibility. Only types the ReqIF
            # importer can actually act on are accepted — the pre-v2 allowlist
            # contained types with no ReqIF path, where the field was a silent
            # no-op. An unknown *or* ineffective type is a request-level 400.
            entity_type = request.data.get("entity_type")
            if entity_type is not None and entity_type not in self._REQIF_ENTITY_TYPES:
                return _reject(
                    f"Unsupported entity_type '{entity_type}' for ReqIF "
                    f"import. Allowed: {sorted(self._REQIF_ENTITY_TYPES)}"
                )

        uploaded_file = request.FILES.get("file")
        if not uploaded_file:
            return _reject(
                "No ReqIF file uploaded. Provide a 'file' field in multipart/form-data."
            )

        # SEC-03: reject before reading the body into memory (ReqIF parsing is
        # the most memory-hungry import path).
        if uploaded_file.size is not None and uploaded_file.size > _MAX_IMPORT_BYTES:
            return _reject(
                f"ReqIF file is too large ({uploaded_file.size} bytes). "
                f"The limit is {_MAX_IMPORT_BYTES} bytes."
            )

        # ADR-014 §2: unreadable/0-byte body is a request-level 400. Read the
        # raw bytes once — they also feed the idempotency fingerprint.
        try:
            raw_body = uploaded_file.read()
        except Exception:
            logger.exception("ReqifImportView: failed to read uploaded file")
            return _reject("ReqIF file could not be read.")
        if not raw_body:
            return _reject("ReqIF file is empty.")
        try:
            reqif_text = raw_body.decode("utf-8")
        except UnicodeDecodeError:
            return _reject("ReqIF file must be UTF-8 encoded.")

        if not reqif_text.strip():
            return _reject("ReqIF file is empty.")

        return reqif_text, raw_body, None

    def _run_reqif_import(
        self,
        reqif_text: str,
        workspace_id: str,
        ctx: Any,
        lang: str,
        dry_run: bool,
        idem_key: str | None,
        fingerprint: str | None = None,
    ) -> tuple[Any, Response | None]:
        """Run ReqifImportService.import_reqif and map failures to Responses.

        ADR-014 §2 maps a file-level ``ReqifParseError`` to 422 ``PARSE_ERROR``
        under contract v2 and to 400 under the legacy rollback (§5). Other
        failures follow the service mapping; every failure releases the open
        idempotency claim (ADR-014 §3). Returns ``(result, None)`` on success
        and ``(None, response)`` otherwise.
        """
        contract_v2 = bool(getattr(settings, "IMPORT_CONTRACT_V2", False))
        try:
            svc = ReqifImportService()
            return (
                svc.import_reqif(
                    reqif_text=reqif_text,
                    workspace_id=workspace_id,
                    ctx=ctx,
                    dry_run=dry_run,
                ),
                None,
            )
        except ReqifParseError as exc:
            _abort_import_idempotency(
                ctx, self._IDEMPOTENCY_ENDPOINT, idem_key, fingerprint
            )
            if contract_v2:
                # ADR-014 §2: file-level parse error -> 422 PARSE_ERROR.
                parse_result = ReqifImportResult.parse_failure(
                    str(exc), dry_run=dry_run, request_id=str(uuid.uuid4())
                )
                return None, Response(
                    parse_result.to_dict(),
                    status=status.HTTP_422_UNPROCESSABLE_ENTITY,
                )
            return None, Response(
                _with_request_id(
                    build_error_response("VALIDATION_ERROR", lang, message=str(exc))
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except ValidationError as exc:
            _abort_import_idempotency(
                ctx, self._IDEMPOTENCY_ENDPOINT, idem_key, fingerprint
            )
            return None, Response(
                _with_request_id(
                    build_error_response("VALIDATION_ERROR", lang, message=str(exc))
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except (NotFoundError, PermissionDeniedError) as exc:
            _abort_import_idempotency(
                ctx, self._IDEMPOTENCY_ENDPOINT, idem_key, fingerprint
            )
            return None, _service_error_response(exc, lang)
        except Exception as exc:
            _abort_import_idempotency(
                ctx, self._IDEMPOTENCY_ENDPOINT, idem_key, fingerprint
            )
            logger.exception("ReqifImportView: unhandled exception")
            return None, _service_error_response(exc, lang)

    @extend_schema(
        # INT-06 finding 078: the import reads request.FILES, but the generated
        # schema declared no requestBody at all — a generated client could not
        # know how to send the file.
        request=OpenApiRequest(
            request=inline_serializer(
                name="ReqifImportUpload",
                fields={
                    "file": serializers.FileField(
                        help_text="ReqIF 1.2 XML file (.reqif / .xml, UTF-8)."
                    ),
                    "entity_type": serializers.CharField(
                        required=False,
                        help_text=(
                            "Optional; if present must be 'Requirement' or "
                            "'StakeholderNeed'."
                        ),
                    ),
                },
            ),
            # The view reads request.FILES, i.e. multipart/form-data only.
        ),
        parameters=[
            OpenApiParameter(
                name="id",
                type=str,
                location=OpenApiParameter.PATH,
                description="Workspace UUID.",
            ),
            OpenApiParameter(
                name="dry_run",
                type=bool,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "When true the whole import pipeline runs and is rolled "
                    "back; the report reflects what a real import would do."
                ),
            ),
        ],
        responses={
            200: OpenApiResponse(
                response=OpenApiTypes.OBJECT,
                description=(
                    "Import result (ADR-014 contract v2): success "
                    "(`failed == 0`), with or without write effect. Body: "
                    "`success` (bool, `true`), `contract` (`\"v2\"`), "
                    "`dry_run` (bool), `counts` (object with `succeeded`, "
                    "`skipped`, `failed`, `total`), `items` (array of objects "
                    "with `row`, `identifier`, `kind`, `status` and "
                    "`cause: {code, message}`), `warnings` (array of strings), "
                    "`idempotent_replay` (bool), `request_id` (string) and the "
                    "legacy additive `needs`/`requirements`/`relations` reports. "
                    "With `IMPORT_CONTRACT_V2=false` the pre-ADR body is "
                    "returned instead (`success` always `true`)."
                ),
            ),
            207: OpenApiResponse(
                response=OpenApiTypes.OBJECT,
                description=(
                    "Partial success (ADR-014 §2): `succeeded > 0` and "
                    "`failed > 0`. Same v2 envelope as the 200 with "
                    "`success: false`, `counts.failed > 0` and no `counts` "
                    "entry counted twice (`succeeded + skipped + failed == "
                    "total`); `items` pinpoints every rejected object."
                ),
            ),
            400: OpenApiResponse(
                response=ErrorResponseSerializer,
                description=(
                    "Request-level error: missing/0-byte file, unknown "
                    "`entity_type`, size limit, unreadable body, overlong "
                    "`Idempotency-Key`."
                ),
            ),
            409: OpenApiResponse(
                response=ErrorResponseSerializer,
                description=(
                    "Idempotency-Key reused (`IDEMPOTENCY_KEY_REUSED`) or in "
                    "flight (`IDEMPOTENCY_IN_FLIGHT`)."
                ),
            ),
            422: OpenApiResponse(
                response=None,
                description=(
                    "Total object failure (ADR-014 §2) or a file-level "
                    "`PARSE_ERROR` (invalid .reqif XML, REQ-L2-RQ-001 AC5)."
                ),
            ),
            500: OpenApiResponse(
                response=ErrorResponseSerializer,
                description="Internal server error.",
            ),
        },
    )
    def post(self, request: Request, pk: str = None, **kwargs: Any) -> Response:
        """Handle ReqIF import POST request.

        Every response body uses the standard error envelope on failure and
        carries ``request_id`` (ADR-014 §1, mirrored from ``X-Request-ID``) so
        a client can correlate a failed import with the server log.
        """
        lang = detect_lang(request)

        if not pk:
            return Response(
                _with_request_id(
                    build_error_response(
                        "VALIDATION_ERROR", lang, message="Workspace ID is required"
                    )
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            ctx = get_auth_context(request)
        except Exception as exc:  # noqa: BLE001 — map any service error uniformly
            return _service_error_response(exc, lang)

        # ADR-014 §5: entity_type handling belongs to the v2 contract. Under
        # the legacy rollback (IMPORT_CONTRACT_V2=false) the field is ignored
        # exactly as it was before v2, so the rollback is complete.
        contract_v2 = bool(getattr(settings, "IMPORT_CONTRACT_V2", False))

        reqif_text, raw_body, upload_error = self._parse_reqif_request(
            request, lang, contract_v2
        )
        if upload_error is not None:
            return upload_error

        dry_run_raw = request.query_params.get("dry_run", "false")
        dry_run = str(dry_run_raw).strip().lower() in ("1", "true", "yes")

        # --- Optional Idempotency-Key (ADR-014 §3) ---
        idem_key = None
        fingerprint = None
        if contract_v2:
            idem_key, fingerprint, idem_error = _begin_import_idempotency(
                request,
                ctx,
                lang,
                raw_body=raw_body,
                endpoint=self._IDEMPOTENCY_ENDPOINT,
                fingerprint_extra=f"dry_run={dry_run}",
            )
            if idem_error is not None:
                return idem_error

        result, import_error = self._run_reqif_import(
            reqif_text, pk, ctx, lang, dry_run, idem_key, fingerprint=fingerprint
        )
        if import_error is not None:
            return import_error

        if not contract_v2:
            # ADR-014 §5 rollback: the pre-v2 response (success hard True, 200),
            # marked deprecated via the Deprecation/Sunset headers.
            legacy_body = {
                "success": True,
                "dry_run": result.dry_run,
                "needs": result.needs.to_dict(),
                "requirements": result.requirements.to_dict(),
                "relations": result.relations.to_dict(),
                "warnings": result.warnings,
            }
            return _apply_import_deprecation_headers(
                Response(legacy_body, status=status.HTTP_200_OK)
            )

        body = result.to_dict()
        http_status = result.http_status

        _finalize_import_idempotency(
            ctx,
            self._IDEMPOTENCY_ENDPOINT,
            idem_key,
            fingerprint,
            result.success,
            http_status,
            body,
        )

        return Response(body, status=http_status)

# ---------------------------------------------------------------------------
# GenericEntityExportView — P2: all transfer-contract entities, all formats
# ---------------------------------------------------------------------------


# The schema gate requires a declared content schema for every 2xx response;
# `OpenApiResponse(description=...)` alone publishes no content type.
_GenericEntityExportSerializer = inline_serializer(
    name="GenericEntityExportResponse",
    fields={
        "entity": serializers.CharField(),
        "export_format": serializers.CharField(),
        "items": serializers.ListField(child=serializers.DictField()),
        "truncated": serializers.BooleanField(),
    },
)


class GenericEntityExportView(APIView):
    """GET /api/v1/workspaces/{id}/export/entity/ — generic artifact export.

    The entity key is the stable id from the artifact-transfer contract, not a
    model name. Formats are json | csv | markdown | pdf; ReqIF and the ZIP
    snapshot have dedicated paths. The row cap is reported in
    ``X-Export-Truncated`` so a caller cannot mistake a partial export for a
    complete one.
    """

    serializer_class = _GenericEntityExportSerializer

    @extend_schema(
        tags=["export"],
        summary="Export any transfer-contract entity in JSON/CSV/Markdown/PDF",
        parameters=[
            OpenApiParameter(
                name="entity",
                type=str,
                required=True,
                description="Stable entity key from the artifact transfer contract.",
            ),
            OpenApiParameter(
                name="export_format",
                type=str,
                required=False,
                description="json (default) | csv | markdown | pdf. Not `format` — DRF consumes ?format for renderer negotiation.",
            ),
        ],
        responses={200: _GenericEntityExportSerializer},
    )
    def get(self, request: Request, pk: str | None = None) -> HttpResponse:
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
        except Exception as exc:  # noqa: BLE001 — uniform service error mapping
            return _service_error_response(exc, lang)

        entity_key = request.query_params.get("entity")
        if not entity_key:
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    message="entity is required (stable artifact-transfer entity key).",
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        # `format` is reserved by DRF content negotiation (?format=csv would 404).
        export_format = request.query_params.get("export_format", "json")

        try:
            result = GenericArtifactExportService().export(
                ctx=ctx,
                workspace_id=pk,
                entity_key=entity_key,
                format=export_format,
            )
        except ValidationError as exc:
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message=str(exc)),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception as exc:
            return _service_error_response(exc, lang)

        response = HttpResponse(result.content, content_type=result.media_type)
        response["Content-Disposition"] = f'attachment; filename="{result.filename}"'
        if result.truncated:
            response["X-Export-Truncated"] = "true"
        return response

# ---------------------------------------------------------------------------
# Snapshot endpoints — P5/P6: full workspace copy / import
# ---------------------------------------------------------------------------

# The project's schema gate requires every APIView to expose a DRF serializer
# (a `responses=` entry alone is not enough). These inline serializers are the
# wire contract for the snapshot endpoints and double as their OpenAPI schema.
_SnapshotExportSerializer = inline_serializer(
    name="WorkspaceSnapshotExportResponse",
    fields={
        "format_version": serializers.CharField(),
        "checksum": serializers.CharField(),
        "source_workspace_id": serializers.CharField(),
        "source_tenant_id": serializers.CharField(),
        "entities": serializers.DictField(),
    },
)
_SnapshotImportSerializer = inline_serializer(
    name="WorkspaceSnapshotImportResponse",
    fields={
        "success": serializers.BooleanField(),
        "workspace_id": serializers.CharField(),
        "created": serializers.DictField(),
        "updated": serializers.DictField(),
        "skipped": serializers.DictField(),
        "reconciled": serializers.DictField(),
        "dry_run": serializers.BooleanField(),
        "warnings": serializers.ListField(child=serializers.CharField()),
        "id_map": serializers.DictField(),
    },
)


class SnapshotExportView(APIView):
    """POST /api/v1/workspaces/{id}/export/snapshot/ — versioned full snapshot."""

    serializer_class = _SnapshotExportSerializer

    @extend_schema(
        tags=["export"],
        summary="Export a versioned snapshot of the whole workspace",
        responses={200: _SnapshotExportSerializer},
    )
    def post(self, request: Request, pk: str | None = None) -> Response:
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            snapshot = WorkspaceSnapshotService().export_snapshot(ctx=ctx, workspace_id=pk)
        except Exception as exc:  # noqa: BLE001 — uniform error envelope
            return _service_error_response(exc, lang)
        return Response(snapshot)


class SnapshotImportView(APIView):
    """POST /api/v1/workspaces/{id}/import/snapshot/ — import into a workspace.

    Body: ``{snapshot, target_workspace_id?, new_workspace_name?, dry_run?,
    conflict_mode?}``. Omitting both target fields is a validation error; a
    missing ``target_workspace_id`` with a name creates a new workspace.

    Real imports run asynchronously (issue #2678): the synchronous path killed
    gunicorn workers on large workspaces and returned 0 rows. Dry-run previews
    stay synchronous because they return the preview result directly.
    """

    serializer_class = _SnapshotImportSerializer

    @extend_schema(
        tags=["import"],
        summary="Import a workspace snapshot into an existing or new workspace",
        responses={200: _SnapshotImportSerializer, 202: _SnapshotImportSerializer},
    )
    def post(self, request: Request, pk: str | None = None) -> Response:
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
        except Exception as exc:  # noqa: BLE001
            return _service_error_response(exc, lang)

        snapshot = request.data.get("snapshot")
        if not isinstance(snapshot, dict):
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message="snapshot must be an object"),
                status=status.HTTP_400_BAD_REQUEST,
            )
        conflict_mode = request.data.get("conflict_mode", "version-guard")
        if conflict_mode != "version-guard" and not ctx.has_role("admin"):
            return Response(
                build_error_response(
                    "PERMISSION_DENIED",
                    lang,
                    message="update/reconcile_status import requires the admin role",
                ),
                status=status.HTTP_403_FORBIDDEN,
            )

        dry_run = bool(request.data.get("dry_run", False))
        target_workspace_id = request.data.get("target_workspace_id") or (
            None if request.data.get("new_workspace_name") else pk
        )
        new_workspace_name = request.data.get("new_workspace_name")

        # Dry-run is a preview (no writes) and stays synchronous for a direct
        # result. Real imports run as a Celery job so large workspaces do not
        # time out / kill the web worker (issue #2678).
        if dry_run:
            try:
                result = WorkspaceSnapshotService().import_snapshot(
                    ctx=ctx,
                    snapshot=snapshot,
                    target_workspace_id=target_workspace_id,
                    new_workspace_name=new_workspace_name,
                    dry_run=True,
                    conflict_mode=conflict_mode,
                )
            except Exception as exc:  # noqa: BLE001
                return _service_error_response(exc, lang)
            return Response(
                {
                    "success": result.success,
                    "workspace_id": str(result.workspace_id),
                    "created": result.created,
                    "updated": result.updated,
                    "skipped": result.skipped,
                    "reconciled": result.reconciled,
                    "dry_run": result.dry_run,
                    "warnings": result.warnings,
                    "id_map": result.id_map,
                }
            )

        from application.tasks import import_workspace_snapshot

        task = import_workspace_snapshot.delay(
            tenant_id=str(ctx.tenant_id),
            user_id=str(ctx.user_id),
            active_roles=list(getattr(ctx, "active_roles", ()) or ()),
            source_workspace_id=str(pk) if pk else None,
            target_workspace_id=str(target_workspace_id) if target_workspace_id else None,
            snapshot=snapshot,
            new_workspace_name=new_workspace_name,
            dry_run=False,
            conflict_mode=conflict_mode,
        )
        status_url = f"/workspaces/{pk}/import/snapshot/{task.id}/status/"
        payload = {
            "status": "pending",
            "task_id": str(task.id),
            "status_url": status_url,
            "dry_run": False,
        }
        # Eager mode (tests/dev): task already ran inline; return its result.
        try:
            if task.ready() and task.successful():
                result_payload = task.result
                if isinstance(result_payload, dict):
                    payload = {
                        **result_payload,
                        "status": "completed",
                        "task_id": str(task.id),
                        "status_url": status_url,
                    }
                    return Response(payload, status=status.HTTP_200_OK)
        except Exception:  # noqa: BLE001 — fall back to pending status
            pass
        return Response(payload, status=status.HTTP_202_ACCEPTED)


class SnapshotImportStatusView(APIView):
    """GET /api/v1/workspaces/{id}/import/snapshot/{task_id}/status/."""

    serializer_class = _SnapshotImportSerializer

    @extend_schema(
        tags=["import"],
        summary="Poll the status of an async snapshot import",
        responses={200: _SnapshotImportSerializer},
    )
    def get(self, request: Request, pk: str | None = None, task_id: str | None = None) -> Response:
        lang = detect_lang(request)
        try:
            get_auth_context(request)
        except Exception as exc:  # noqa: BLE001
            return _service_error_response(exc, lang)

        from celery.result import AsyncResult

        result = AsyncResult(str(task_id))
        state = (result.state or "PENDING").lower()
        if state == "success":
            data = result.result if isinstance(result.result, dict) else {}
            return Response({**data, "status": "completed", "task_id": str(task_id)})
        if state == "failure":
            message = str(result.result) if result.result else "Import failed"
            return Response(
                {
                    "status": "failed",
                    "task_id": str(task_id),
                    "error_message": message[:1000],
                    "success": False,
                    "dry_run": False,
                },
                status=status.HTTP_200_OK,
            )
        # pending/started/retry/...
        normalized = "pending" if state in {"pending", "received", "started", "retry"} else state
        return Response({"status": normalized, "task_id": str(task_id), "dry_run": False})


# ---------------------------------------------------------------------------
# ZIP full-snapshot endpoints — R1/P5 (D14a/D14b/D14c/D16)
# ---------------------------------------------------------------------------

# Same inline-serializer + error-envelope convention as the JSON snapshot
# endpoints above: the serializer is both the OpenAPI wire contract and the
# required ``serializer_class`` for the project's schema gate.
_ZipSnapshotStartSerializer = inline_serializer(
    name="WorkspaceZipSnapshotStartResponse",
    fields={
        "export_id": serializers.CharField(required=False),
        "task_id": serializers.CharField(required=False),
        "status": serializers.CharField(required=False),
        "checksum_sha256": serializers.CharField(required=False, allow_null=True),
        "size_bytes": serializers.IntegerField(required=False, allow_null=True),
        "status_url": serializers.CharField(required=False),
        "download_url": serializers.CharField(required=False),
        "dry_run": serializers.BooleanField(required=False),
        "source_workspace_id": serializers.CharField(required=False),
        "target_workspace_id": serializers.CharField(required=False, allow_null=True),
        "cross_tenant": serializers.BooleanField(required=False),
        "preview": serializers.DictField(required=False),
    },
)
_ZipSnapshotStatusSerializer = inline_serializer(
    name="WorkspaceZipSnapshotStatusResponse",
    fields={
        "export_id": serializers.CharField(),
        "status": serializers.CharField(),
        "source_workspace_id": serializers.CharField(),
        "format_version": serializers.CharField(),
        "checksum_sha256": serializers.CharField(allow_null=True),
        "content_checksum_sha256": serializers.CharField(allow_null=True),
        "size_bytes": serializers.IntegerField(allow_null=True),
        "expires_at": serializers.CharField(allow_null=True),
        "download_url": serializers.CharField(allow_null=True),
        "error_message": serializers.CharField(),
        "metadata": serializers.DictField(),
    },
)
_ZipSnapshotDownloadSerializer = inline_serializer(
    name="WorkspaceZipSnapshotDownloadResponse",
    fields={
        "export_id": serializers.CharField(),
        "checksum_sha256": serializers.CharField(allow_null=True),
    },
)


class ZipSnapshotExportStartView(APIView):
    """POST /api/v1/workspaces/{id}/export/snapshot/zip/ — queue a ZIP export.

    Body: ``{target_workspace_id?, dry_run?}``. A dry run returns entity counts
    only (no file, no queued job) and is mandatory for cross-tenant transfers.
    """

    serializer_class = _ZipSnapshotStartSerializer

    @extend_schema(
        tags=["export"],
        summary="Start an async versioned ZIP snapshot export",
        request=_ZipSnapshotStartSerializer,
        responses={200: _ZipSnapshotStartSerializer, 202: _ZipSnapshotStartSerializer},
    )
    def post(self, request: Request, pk: str | None = None) -> Response:
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            result = ZipSnapshotExportService().start_export(
                ctx=ctx,
                workspace_id=pk,
                target_workspace_id=request.data.get("target_workspace_id") or None,
                dry_run=bool(request.data.get("dry_run", False)),
            )
        except Exception as exc:  # noqa: BLE001 — uniform error envelope
            return _service_error_response(exc, lang)
        response_status = (
            status.HTTP_200_OK if result.get("dry_run") else status.HTTP_202_ACCEPTED
        )
        return Response(result, status=response_status)


class ZipSnapshotExportStatusView(APIView):
    """GET /api/v1/workspaces/{id}/export/snapshot/zip/{export_id}/status/."""

    serializer_class = _ZipSnapshotStatusSerializer

    @extend_schema(
        tags=["export"],
        summary="Poll the status of a ZIP snapshot export",
        responses={200: _ZipSnapshotStatusSerializer},
    )
    def get(
        self, request: Request, pk: str | None = None, export_id: str | None = None
    ) -> Response:
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            result = ZipSnapshotExportService().get_status(
                ctx=ctx, workspace_id=pk, export_id=export_id
            )
        except Exception as exc:  # noqa: BLE001
            return _service_error_response(exc, lang)
        return Response(
            {
                "export_id": result.export_id,
                "status": result.status,
                "source_workspace_id": result.source_workspace_id,
                "format_version": result.format_version,
                "checksum_sha256": result.checksum_sha256,
                "content_checksum_sha256": result.content_checksum_sha256,
                "size_bytes": result.size_bytes,
                "expires_at": result.expires_at,
                "download_url": result.download_url,
                "error_message": result.error_message,
                "metadata": result.metadata,
            }
        )


class ZipSnapshotExportDownloadView(APIView):
    """GET /api/v1/workspaces/{id}/export/snapshot/zip/{export_id}/download/."""

    serializer_class = _ZipSnapshotDownloadSerializer

    @extend_schema(
        tags=["export"],
        summary="Download a completed ZIP snapshot",
        responses={
            200: OpenApiResponse(description="Versioned ZIP snapshot", response=OpenApiTypes.BINARY)
        },
    )
    def get(
        self, request: Request, pk: str | None = None, export_id: str | None = None
    ) -> HttpResponse:
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            service = ZipSnapshotExportService()
            result = service.get_status(ctx=ctx, workspace_id=pk, export_id=export_id)
            path = service.download_path(ctx=ctx, workspace_id=pk, export_id=export_id)
            response = FileResponse(
                open(path, "rb"),
                content_type="application/zip",
                as_attachment=True,
                filename=f"workspace-snapshot-{result.export_id}.zip",
            )
            if result.checksum_sha256:
                response["X-Checksum-SHA256"] = result.checksum_sha256
            return response
        except Exception as exc:  # noqa: BLE001
            return _service_error_response(exc, lang)
