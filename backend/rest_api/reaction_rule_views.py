"""REST surface for reaction rules (SPEC-reaction-rules 6.7).

All routes are thin adapters over :class:`application.reaction_rule_service.
ReactionRuleService` (ADR-01: no ORM access here).  The service enforces the
scope gates: rules/job reads need admin or editor in the relevant workspace,
rule writes need workspace admin for a workspace rule and tenant-admin for a
tenant-wide rule, and every path honours the API-key workspace fence.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from drf_spectacular.drainage import set_override
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
)
from rest_framework import exceptions, serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.reaction_rule_service import (
    ReactionRuleService,
    RuleValidationError,
)
from application.reaction_rules.engine import RuleBlocked
from auth_tenancy.admin_gates import is_tenant_admin
from auth_tenancy.resource_scope import (
    WORKSPACE_TARGET_MISMATCH_DENIAL,
    resolve_create_workspace_mismatch,
)
from auth_tenancy.services.authorization import (
    operation_for_method,
    scope_denial_reason,
)
from persistence.errors import NotFoundError, PermissionDeniedError, ValidationError
from rest_api.auth_enforcer import RbacPermission, get_auth_context
from rest_api.serializers import (
    StandardPagination,
    build_error_response,
    detect_lang,
)
from rest_api.serializers_write_envelope import RuleWarningSerializer

# ---------------------------------------------------------------------------
# Wire serializers (also the OpenAPI schemas)
# ---------------------------------------------------------------------------


class ReactionRuleSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    workspace_id = serializers.UUIDField(allow_null=True)
    key = serializers.CharField()
    name = serializers.CharField()
    item_type = serializers.CharField()
    active = serializers.BooleanField()
    order = serializers.IntegerField()
    trigger = serializers.DictField()
    condition = serializers.CharField(allow_blank=True)
    actions = serializers.ListField(child=serializers.DictField())
    matrices = serializers.DictField()
    error = serializers.CharField(allow_blank=True)
    version = serializers.IntegerField()
    created_at = serializers.CharField(allow_null=True, required=False)
    modified_at = serializers.CharField(allow_null=True, required=False)


class ReactionRuleWriteSerializer(serializers.Serializer):
    """Body of create/update. Rule-shape validation belongs to the service."""

    workspace_id = serializers.UUIDField(allow_null=True, required=False)
    key = serializers.CharField(max_length=100, required=False)
    name = serializers.CharField(max_length=200, required=False)
    item_type = serializers.CharField(max_length=64, required=False)
    active = serializers.BooleanField(required=False)
    order = serializers.IntegerField(required=False)
    trigger = serializers.DictField(required=False)
    condition = serializers.CharField(required=False, allow_blank=True)
    actions = serializers.ListField(child=serializers.DictField(), required=False)
    matrices = serializers.DictField(required=False)
    expected_version = serializers.IntegerField(required=False)


class ReactionRuleValidateSerializer(ReactionRuleWriteSerializer):
    rule_id = serializers.UUIDField(required=False)


class ReactionRulePageSerializer(serializers.Serializer):
    count = serializers.IntegerField()
    next = serializers.CharField(allow_null=True)
    previous = serializers.CharField(allow_null=True)
    page_size = serializers.IntegerField()
    max_page_size = serializers.IntegerField()
    results = ReactionRuleSerializer(many=True)


#: 200 body of ``GET /api/v1/reaction-rules/``. ``many=False`` is mandatory:
#: the view exposes a dynamic ``action`` (``list`` for GET) for the
#: API-key-fence check, and drf-spectacular's list-view heuristic would
#: otherwise wrap this already-paginated envelope in a synthetic array.
_RULE_PAGE_RESPONSE = ReactionRulePageSerializer(many=False)
set_override(_RULE_PAGE_RESPONSE, "many", False)


class ReactionRuleValidationErrorSerializer(serializers.Serializer):
    code = serializers.CharField()
    message = serializers.CharField()


class WorkspaceIssueSerializer(serializers.Serializer):
    workspace_id = serializers.UUIDField()
    workspace_name = serializers.CharField()
    state = serializers.CharField()


class ReactionRuleValidationReportSerializer(serializers.Serializer):
    errors = ReactionRuleValidationErrorSerializer(many=True)
    cycle = serializers.ListField(
        child=serializers.ListField(child=serializers.CharField()),
        allow_null=True,
    )
    cycle_path = serializers.CharField(allow_null=True, required=False)
    workspace_issues = WorkspaceIssueSerializer(many=True)


class ReactionRuleDryRunRequestSerializer(serializers.Serializer):
    item_id = serializers.UUIDField()
    to_state = serializers.CharField(
        required=False,
        allow_blank=False,
        help_text=(
            "Optional target state for a transition-triggered rule. Must be "
            "one of the rule's configured trigger targets; validate against "
            "the rule trigger (400 otherwise)."
        ),
    )


class ReactionRuleBlockedSerializer(serializers.Serializer):
    rule_name = serializers.CharField()
    detail = serializers.CharField()


class ReactionRuleOutcomeSerializer(serializers.Serializer):
    changes = serializers.DictField()
    warnings = RuleWarningSerializer(many=True)
    comments = serializers.ListField(child=serializers.CharField())
    manual_overrides = serializers.ListField(
        child=serializers.CharField(), required=False
    )
    blocked = ReactionRuleBlockedSerializer(required=False)


class ReactionRuleDryRunResponseSerializer(serializers.Serializer):
    """Single outcome, or per-target-state outcomes for a transition rule."""

    changes = serializers.DictField(required=False)
    warnings = RuleWarningSerializer(many=True, required=False)
    comments = serializers.ListField(
        child=serializers.CharField(), required=False
    )
    manual_overrides = serializers.ListField(
        child=serializers.CharField(), required=False
    )
    blocked = ReactionRuleBlockedSerializer(required=False)
    to_states = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        help_text="Every configured target state when no to_state was supplied.",
    )
    outcomes = serializers.DictField(
        required=False,
        help_text="Map: target state -> RuleOutcome payload.",
    )


class ReactionJobSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    rule_id = serializers.UUIDField(allow_null=True)
    rule_name = serializers.CharField(allow_null=True, required=False)
    source_artifact_id = serializers.UUIDField(allow_null=True)
    triggered_by_id = serializers.UUIDField(allow_null=True)
    status = serializers.CharField()
    kind = serializers.CharField()
    workspace_id = serializers.UUIDField(allow_null=True)
    item_type = serializers.CharField()
    total = serializers.IntegerField()
    changed = serializers.IntegerField()
    skipped = serializers.IntegerField()
    failed_count = serializers.IntegerField()
    errors = serializers.ListField(child=serializers.DictField())
    loop_detected = serializers.BooleanField()
    resume_cursor = serializers.CharField(allow_blank=True)
    created_at = serializers.CharField(allow_null=True, required=False)
    modified_at = serializers.CharField(allow_null=True, required=False)


class ReactionJobPageSerializer(serializers.Serializer):
    count = serializers.IntegerField()
    next = serializers.CharField(allow_null=True)
    previous = serializers.CharField(allow_null=True)
    page_size = serializers.IntegerField()
    max_page_size = serializers.IntegerField()
    results = ReactionJobSerializer(many=True)


class ReactionRuleLogEntrySerializer(serializers.Serializer):
    rule = serializers.CharField(allow_null=True, required=False)
    rule_id = serializers.CharField(allow_null=True, required=False)
    item_type = serializers.CharField()
    item_id = serializers.UUIDField()
    timestamp = serializers.CharField(allow_null=True)
    actor = serializers.CharField()
    attribute = serializers.CharField(allow_null=True, required=False)
    old = serializers.JSONField(required=False, allow_null=True)
    new = serializers.JSONField(required=False, allow_null=True)
    code = serializers.CharField(allow_null=True, required=False)
    detail = serializers.CharField(allow_null=True, required=False)


class ReactionRuleLogPageSerializer(serializers.Serializer):
    count = serializers.IntegerField()
    next = serializers.CharField(allow_null=True)
    previous = serializers.CharField(allow_null=True)
    page_size = serializers.IntegerField()
    max_page_size = serializers.IntegerField()
    results = ReactionRuleLogEntrySerializer(many=True)


class ReactionRuleCapabilitiesSerializer(serializers.Serializer):
    item_type = serializers.CharField()
    fields = serializers.DictField(child=serializers.DictField())
    functions = serializers.ListField(child=serializers.CharField())
    link_types = serializers.DictField(
        child=serializers.ListField(child=serializers.CharField())
    )


class ReactionRuleRecomputeSerializer(serializers.Serializer):
    workspace_id = serializers.UUIDField()
    item_type = serializers.CharField()
    resume_job_id = serializers.UUIDField(required=False)


# ---------------------------------------------------------------------------
# Error mapping
# ---------------------------------------------------------------------------


def _error_response(exc: Exception, lang: str) -> Response:
    if isinstance(exc, PermissionDeniedError):
        return Response(
            build_error_response("PERMISSION_DENIED", lang, message=str(exc) or None),
            status=status.HTTP_403_FORBIDDEN,
        )
    if isinstance(exc, NotFoundError):
        return Response(
            build_error_response("NOT_FOUND", lang, message=str(exc) or None),
            status=status.HTTP_404_NOT_FOUND,
        )
    if isinstance(exc, RuleBlocked):
        return Response(
            build_error_response(
                "RULE_BLOCKED",
                lang,
                message=str(exc) or None,
                details={"rule_name": exc.rule_name},
            ),
            status=status.HTTP_400_BAD_REQUEST,
        )
    if isinstance(exc, RuleValidationError):
        details = {"cycle": [list(node) for node in exc.cycle]} if exc.cycle else None
        return Response(
            build_error_response(
                exc.code, lang, message=exc.message, details=details
            ),
            status=status.HTTP_400_BAD_REQUEST,
        )
    if isinstance(exc, ValidationError):
        return Response(
            build_error_response(
                "VALIDATION_ERROR", lang, message=str(exc) or None
            ),
            status=status.HTTP_400_BAD_REQUEST,
        )
    raise exc


def _bad_request(lang: str, message: str, details: Any = None) -> Response:
    return Response(
        build_error_response("VALIDATION_ERROR", lang, message=message, details=details),
        status=status.HTTP_400_BAD_REQUEST,
    )


def _parse_uuid(raw: Any, name: str) -> UUID:
    if raw is None or raw == "":
        raise ValidationError(f"'{name}' is required.")
    try:
        return UUID(str(raw))
    except (ValueError, TypeError, AttributeError):
        raise ValidationError(f"'{name}' must be a valid UUID.") from None


def _paginated(
    request: Request, items: list[Any], page_serializer: type[serializers.Serializer]
) -> Response:
    paginator = StandardPagination()
    page = paginator.paginate_queryset(items, request)
    return paginator.get_paginated_response(page)


def _cycle_path(cycle: Any) -> str | None:
    if not cycle:
        return None
    single = len({item_type for item_type, _field in cycle}) == 1
    return " → ".join(
        field if single else f"{item_type}.{field}"
        for item_type, field in cycle
    )


def _service() -> ReactionRuleService:
    return ReactionRuleService()




class ReactionRuleRbacPermission(RbacPermission):
    """RBAC gate that lets a pure tenant-admin through to the service gate.

    The flat reaction-rule routes carry no ``workspace_id`` in the URL, so the
    default RBAC matrix resolves only the caller's workspace role union and a
    tenant admin holding no workspace role would be denied before the service
    can see ``is_tenant_admin(ctx)``. The capability tier (read-only keys,
    governance) is still enforced here; workspace-wide authority for tenant-wide
    rules stays in ``ReactionRuleService``.
    """

    def has_permission(self, request: Any, view: Any) -> bool:
        ctx = getattr(request, "auth_context", None)
        if ctx is not None and is_tenant_admin(ctx) and not ctx.api_key_workspace_ids:
            operation = operation_for_method(request.method)
            denial = scope_denial_reason(ctx.scope, operation)
            if denial:
                raise exceptions.PermissionDenied(detail=denial)
            return True
        return super().has_permission(request, view)


class _ReactionRuleView(APIView):
    permission_classes = (ReactionRuleRbacPermission,)


# ---------------------------------------------------------------------------
# Collections + CRUD
# ---------------------------------------------------------------------------


class ReactionRuleCollectionView(_ReactionRuleView):
    """GET/POST ``/api/v1/reaction-rules/``."""

    # Only the GET list opts into the filtered-fence mode; POST (create) must
    # go through the normal fail-closed fence and target-workspace checks.
    api_key_fence_mode = "filter"

    @property
    def action(self):
        request = getattr(self, "request", None)
        return "list" if getattr(request, "method", None) == "GET" else "create"

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "workspace_id",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Optional workspace filter (must be readable).",
            ),
            OpenApiParameter(
                "item_type",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Optional artifact type filter.",
            ),
        ],
        responses={
            200: OpenApiResponse(
                response=_RULE_PAGE_RESPONSE,
                description="Rules visible to the caller (workspace + tenant-wide).",
            ),
            403: OpenApiResponse(description="Admin or editor role required."),
        },
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            workspace_id = None
            raw_ws = request.query_params.get("workspace_id")
            if raw_ws not in (None, ""):
                workspace_id = _parse_uuid(raw_ws, "workspace_id")
            item_type = request.query_params.get("item_type") or None
            rules = _service().list(
                ctx, workspace_id=workspace_id, item_type=item_type
            )
        except Exception as exc:  # noqa: BLE001 — mapped below
            return _error_response(exc, lang)
        payload = [_service().rule_payload(rule) for rule in rules]
        return _paginated(request, payload, ReactionRulePageSerializer)

    @extend_schema(
        request=ReactionRuleWriteSerializer,
        responses={
            201: OpenApiResponse(
                response=ReactionRuleSerializer, description="The created rule."
            ),
            400: OpenApiResponse(description="Invalid rule (RULE_* error code)."),
            403: OpenApiResponse(
                description="Workspace admin or tenant admin required."
            ),
        },
    )
    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        if resolve_create_workspace_mismatch(request):
            return Response(
                build_error_response(
                    "PERMISSION_DENIED",
                    lang,
                    message=WORKSPACE_TARGET_MISMATCH_DENIAL,
                ),
                status=status.HTTP_403_FORBIDDEN,
            )
        body = request.data if isinstance(request.data, dict) else None
        if body is None:
            return _bad_request(lang, "Request body must be a JSON object.")
        try:
            ctx = get_auth_context(request)
            rule = _service().create(ctx, **dict(body))
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc, lang)
        return Response(
            _service().rule_payload(rule), status=status.HTTP_201_CREATED
        )


class ReactionRuleDetailView(_ReactionRuleView):
    """GET/PUT/PATCH/DELETE ``/api/v1/reaction-rules/<rule_id>/``."""

    @extend_schema(
        responses={
            200: OpenApiResponse(response=ReactionRuleSerializer),
            403: OpenApiResponse(description="Admin or editor role required."),
            404: OpenApiResponse(description="Rule not found."),
        }
    )
    def get(
        self, request: Request, rule_id: UUID, *args: Any, **kwargs: Any
    ) -> Response:
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            rule = _service().get(ctx, rule_id)
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc, lang)
        return Response(_service().rule_payload(rule))

    def _update(self, request: Request, rule_id: UUID, partial: bool) -> Response:
        lang = detect_lang(request)
        body = request.data if isinstance(request.data, dict) else None
        if body is None:
            return _bad_request(lang, "Request body must be a JSON object.")
        fields = dict(body)
        expected_version = fields.pop("expected_version", None)
        try:
            ctx = get_auth_context(request)
            service = _service()
            if expected_version is not None:
                current = service.get(ctx, rule_id)
                try:
                    expected = int(expected_version)
                except (TypeError, ValueError):
                    return _bad_request(
                        lang, "'expected_version' must be an integer."
                    )
                if current.version != expected:
                    return Response(
                        build_error_response("CONFLICT", lang),
                        status=status.HTTP_409_CONFLICT,
                    )
            rule = service.update(ctx, rule_id, **fields)
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc, lang)
        return Response(service.rule_payload(rule))

    @extend_schema(
        request=ReactionRuleWriteSerializer,
        responses={
            200: OpenApiResponse(response=ReactionRuleSerializer),
            400: OpenApiResponse(description="Invalid rule (RULE_* error code)."),
            403: OpenApiResponse(
                description="Workspace admin or tenant admin required."
            ),
            404: OpenApiResponse(description="Rule not found."),
            409: OpenApiResponse(description="Stale expected_version."),
        },
    )
    def put(
        self, request: Request, rule_id: UUID, *args: Any, **kwargs: Any
    ) -> Response:
        return self._update(request, rule_id, partial=False)

    @extend_schema(
        request=ReactionRuleWriteSerializer,
        responses={
            200: OpenApiResponse(response=ReactionRuleSerializer),
            400: OpenApiResponse(description="Invalid rule (RULE_* error code)."),
            403: OpenApiResponse(
                description="Workspace admin or tenant admin required."
            ),
            404: OpenApiResponse(description="Rule not found."),
            409: OpenApiResponse(description="Stale expected_version."),
        },
    )
    def patch(
        self, request: Request, rule_id: UUID, *args: Any, **kwargs: Any
    ) -> Response:
        return self._update(request, rule_id, partial=True)

    @extend_schema(
        responses={
            204: OpenApiResponse(description="Rule deleted."),
            403: OpenApiResponse(
                description="Workspace admin or tenant admin required."
            ),
            404: OpenApiResponse(description="Rule not found."),
        }
    )
    def delete(
        self, request: Request, rule_id: UUID, *args: Any, **kwargs: Any
    ) -> Response:
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            _service().delete(ctx, rule_id)
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc, lang)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ReactionRuleValidateView(_ReactionRuleView):
    """POST ``/api/v1/reaction-rules/validate/``."""

    @extend_schema(
        request=ReactionRuleValidateSerializer,
        responses={
            200: OpenApiResponse(response=ReactionRuleValidationReportSerializer),
            400: OpenApiResponse(description="Malformed body."),
            403: OpenApiResponse(description="Write authority for the scope required."),
        },
    )
    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        body = request.data if isinstance(request.data, dict) else None
        if body is None:
            return _bad_request(lang, "Request body must be a JSON object.")
        try:
            ctx = get_auth_context(request)
            report = _service().validate(ctx, dict(body))
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc, lang)
        return Response(
            {
                "errors": report.errors,
                "cycle": (
                    [list(node) for node in report.cycle]
                    if report.cycle
                    else None
                ),
                "cycle_path": _cycle_path(report.cycle),
                "workspace_issues": report.workspace_issues,
            }
        )


class ReactionRuleDryRunView(_ReactionRuleView):
    """POST ``/api/v1/reaction-rules/<rule_id>/dry-run/``."""

    @extend_schema(
        request=ReactionRuleDryRunRequestSerializer,
        responses={
            200: OpenApiResponse(response=ReactionRuleDryRunResponseSerializer),
            400: OpenApiResponse(description="Missing/malformed item_id or to_state."),
            403: OpenApiResponse(description="Admin or editor role required."),
            404: OpenApiResponse(description="Rule or item not found/hidden."),
        },
    )
    def post(
        self, request: Request, rule_id: UUID, *args: Any, **kwargs: Any
    ) -> Response:
        lang = detect_lang(request)
        body = request.data if isinstance(request.data, dict) else None
        if body is None:
            return _bad_request(lang, "Request body must be a JSON object.")
        raw_item = body.get("item_id")
        if raw_item in (None, ""):
            return _bad_request(lang, "'item_id' is required.")
        try:
            item_id = UUID(str(raw_item))
        except (ValueError, TypeError, AttributeError):
            return _bad_request(lang, "'item_id' must be a valid UUID.")
        to_state = body.get("to_state")
        if to_state is not None:
            if not isinstance(to_state, str) or not to_state.strip():
                return _bad_request(lang, "'to_state' must be a non-empty string.")
            to_state = to_state.strip()
        try:
            ctx = get_auth_context(request)
            payload = _service().dry_run(ctx, rule_id, item_id, to_state=to_state)
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc, lang)
        return Response(payload)


# ---------------------------------------------------------------------------
# Jobs / recompute / protocol
# ---------------------------------------------------------------------------


class ReactionRuleJobsListView(_ReactionRuleView):
    """GET ``/api/v1/reaction-rules/jobs/``."""

    @extend_schema(
        parameters=[
            OpenApiParameter("workspace_id", type=str, location=OpenApiParameter.QUERY, required=False),
            OpenApiParameter("rule_id", type=str, location=OpenApiParameter.QUERY, required=False),
            OpenApiParameter("status", type=str, location=OpenApiParameter.QUERY, required=False),
        ],
        responses={
            200: OpenApiResponse(response=ReactionJobPageSerializer),
            400: OpenApiResponse(description="Malformed filter."),
            403: OpenApiResponse(description="Admin or editor role required."),
        },
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            raw_ws = request.query_params.get("workspace_id")
            workspace_id = (
                _parse_uuid(raw_ws, "workspace_id")
                if raw_ws not in (None, "")
                else None
            )
            raw_rule = request.query_params.get("rule_id")
            rule_id = (
                _parse_uuid(raw_rule, "rule_id")
                if raw_rule not in (None, "")
                else None
            )
            status_filter = request.query_params.get("status") or None
            jobs = _service().jobs(
                ctx,
                workspace_id=workspace_id,
                rule_id=rule_id,
                status=status_filter,
            )
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc, lang)
        payload = [_service().job_payload(job) for job in jobs]
        return _paginated(request, payload, ReactionJobPageSerializer)


class ReactionRuleJobRetryView(_ReactionRuleView):
    """POST ``/api/v1/reaction-rules/jobs/<job_id>/retry/``."""

    @extend_schema(
        request=None,
        responses={
            200: OpenApiResponse(response=ReactionJobSerializer),
            400: OpenApiResponse(description="Job cannot be retried."),
            403: OpenApiResponse(description="Admin authority required."),
            404: OpenApiResponse(description="Job not found."),
        },
    )
    def post(
        self, request: Request, job_id: UUID, *args: Any, **kwargs: Any
    ) -> Response:
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            job = _service().job_retry(ctx, job_id)
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc, lang)
        return Response(_service().job_payload(job))


class ReactionRuleJobCancelView(_ReactionRuleView):
    """POST ``/api/v1/reaction-rules/jobs/<job_id>/cancel/``."""

    @extend_schema(
        request=None,
        responses={
            200: OpenApiResponse(response=ReactionJobSerializer),
            403: OpenApiResponse(description="Admin authority required."),
            404: OpenApiResponse(description="Job not found."),
        },
    )
    def post(
        self, request: Request, job_id: UUID, *args: Any, **kwargs: Any
    ) -> Response:
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            job = _service().job_cancel(ctx, job_id)
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc, lang)
        return Response(_service().job_payload(job))


class ReactionRuleRecomputeView(_ReactionRuleView):
    """POST ``/api/v1/reaction-rules/recompute/``."""

    @extend_schema(
        request=ReactionRuleRecomputeSerializer,
        responses={
            200: OpenApiResponse(response=ReactionJobSerializer),
            400: OpenApiResponse(description="Missing/invalid workspace_id or item_type."),
            403: OpenApiResponse(description="Workspace admin required."),
            404: OpenApiResponse(description="Workspace not found."),
        },
    )
    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        body = request.data if isinstance(request.data, dict) else None
        if body is None:
            return _bad_request(lang, "Request body must be a JSON object.")
        try:
            workspace_id = _parse_uuid(body.get("workspace_id"), "workspace_id")
            item_type = body.get("item_type")
            if not item_type:
                return _bad_request(lang, "'item_type' is required.")
            raw_resume = body.get("resume_job_id")
            resume_job_id = (
                _parse_uuid(raw_resume, "resume_job_id")
                if raw_resume not in (None, "")
                else None
            )
            ctx = get_auth_context(request)
            job = _service().recompute(
                ctx,
                workspace_id,
                str(item_type),
                resume_job_id=resume_job_id,
            )
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc, lang)
        return Response(_service().job_payload(job))


class ReactionRuleLogView(_ReactionRuleView):
    """GET ``/api/v1/reaction-rules/log/`` — the rule protocol from audit."""

    @extend_schema(
        parameters=[
            OpenApiParameter("workspace_id", type=str, location=OpenApiParameter.QUERY, required=False),
            OpenApiParameter("rule_id", type=str, location=OpenApiParameter.QUERY, required=False),
        ],
        responses={
            200: OpenApiResponse(response=ReactionRuleLogPageSerializer),
            400: OpenApiResponse(description="Malformed filter."),
            403: OpenApiResponse(description="Admin or editor role required."),
        },
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            raw_ws = request.query_params.get("workspace_id")
            workspace_id = (
                _parse_uuid(raw_ws, "workspace_id")
                if raw_ws not in (None, "")
                else None
            )
            raw_rule = request.query_params.get("rule_id")
            rule_id = (
                _parse_uuid(raw_rule, "rule_id")
                if raw_rule not in (None, "")
                else None
            )
            rows = _service().log(
                ctx, workspace_id=workspace_id, rule_id=rule_id
            )
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc, lang)
        return _paginated(request, rows, ReactionRuleLogPageSerializer)


class ReactionRuleCapabilitiesView(_ReactionRuleView):
    """GET ``/api/v1/reaction-rules/capabilities/?workspace_id=&item_type=``."""

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "workspace_id",
                type=str,
                location=OpenApiParameter.QUERY,
                required=True,
            ),
            OpenApiParameter(
                "item_type",
                type=str,
                location=OpenApiParameter.QUERY,
                required=True,
            ),
        ],
        responses={
            200: OpenApiResponse(response=ReactionRuleCapabilitiesSerializer),
            400: OpenApiResponse(description="Missing/invalid query parameter."),
            403: OpenApiResponse(description="Admin or editor role required."),
            404: OpenApiResponse(description="Workspace not found."),
        },
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        try:
            workspace_id = _parse_uuid(
                request.query_params.get("workspace_id"), "workspace_id"
            )
            item_type = request.query_params.get("item_type")
            if not item_type:
                return _bad_request(lang, "'item_type' is required.")
            ctx = get_auth_context(request)
            payload = _service().capabilities(ctx, workspace_id, item_type)
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc, lang)
        return Response(payload)


__all__ = [
    "ReactionRuleCapabilitiesView",
    "ReactionRuleCollectionView",
    "ReactionRuleDetailView",
    "ReactionRuleDryRunView",
    "ReactionRuleJobCancelView",
    "ReactionRuleJobRetryView",
    "ReactionRuleJobsListView",
    "ReactionRuleLogView",
    "ReactionRuleRecomputeView",
    "ReactionRuleValidateView",
]
