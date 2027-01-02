"""
SysEng 2.0 N3 (`traceability.suggest_links`, Phase 4b, first stage) — REST endpoint.

UMSETZUNGSPLAN_SYSENG_2.0.md §3.2 + §4 Phase 4b. Mirrors
``rest_api/audit_views.py::WorkspaceAuditAiReviewView`` (N8): a thin
HTTP <-> service translation over the Layer-2
``application.traceability_suggest_service.TraceabilitySuggestService``
facade (ADR-01 — no direct model/RuleEngine access in the view).

  POST /api/v1/workspaces/<workspace_id>/traceability/suggest-links/
       Run the SE-Auditor, filter findings that name a missing trace link
       (TRACE-P1/-P1b/-P2), rank each finding's deterministic candidate pool
       via the LLM adapter (mock by default), and persist the top candidate as
       an open reviewable trace_link suggestion. Every returned
       finding/candidate reference is resolved against the real audit run and
       the real candidate search (see TraceabilitySuggestService's
       referential-integrity guarantee); humans still accept/reject the
       persisted suggestions through the separate suggestion endpoints. No
       pgvector / embedding dependency anywhere in this codepath (§3.2
       first-stage acceptance criterion). Optional query params: ``scope``
       (document|project|global, default: project) and
       ``scope_artifact_id`` (required when scope=document).

       ``?async=true`` (issue #1197): the run takes ~94.5 s on a large
       workspace, so instead of blocking the request thread the endpoint
       dispatches it to a Celery worker and answers ``202`` with a
       ``task_id`` to poll at
       ``GET /api/v1/traceability/suggest-links-status/{task_id}/``. Mirrors
       the requirement-bundle ``?mode=compressed&async=true`` branch.

  GET /api/v1/traceability/suggest-links-status/<task_id>/
       Poll the task dispatched by the async branch above.
"""
from __future__ import annotations

import logging
from typing import Any

from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.base import (
    NotFoundError,
    PermissionDeniedError,
    ProducerContextRequiredError,
    ValidationError,
)
from application.traceability_suggest_service import (
    SuggestLinksResponseError,
    TraceabilitySuggestService,
)
from rest_api.auth_enforcer import get_auth_context
from rest_api.platform_schema_serializers import (
    SuggestLinksDispatchSerializer,
    SuggestLinksResultSerializer,
    SuggestLinksStatusSerializer,
)
from rest_api.serializers import build_error_response, detect_lang
from traceability.audit import AuditScope

logger = logging.getLogger(__name__)

_VALID_SCOPES = frozenset({"document", "project", "global"})


def _parse_scopes(request: Request) -> list[AuditScope] | None:
    """Build the AuditScope list from query params, or None for the default.

    Mirrors ``rest_api/audit_views.py::_parse_scopes``.
    """
    scope = request.query_params.get("scope")
    if not scope:
        return None
    if scope not in _VALID_SCOPES:
        raise ValueError(f"Invalid scope '{scope}'.")
    artifact_id = request.query_params.get("scope_artifact_id") or None
    if scope == "document" and not artifact_id:
        raise ValueError("scope_artifact_id is required when scope=document.")
    return [AuditScope(scope, artifact_id=artifact_id)]


class WorkspaceTraceabilitySuggestLinksView(APIView):
    """POST /api/v1/workspaces/<workspace_id>/traceability/suggest-links/ — SysEng 2.0 N3.

    Runs the SE-Auditor (Phase 3) and ranks plausible link targets for
    missing-link findings via the LLM adapter. The run creates open suggestions
    and proposal links, but does not confirm them; humans decide each one via
    the existing suggestion accept/reject endpoints.
    """

    @extend_schema(
        request=None,
        parameters=[
            OpenApiParameter(
                "scope",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Baseline scope (document|project|global); defaults to project."
                ),
            ),
            OpenApiParameter(
                "scope_artifact_id",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Document root; required when scope=document.",
            ),
            OpenApiParameter(
                "async",
                type=bool,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "'true' dispatches the ~95 s run to a Celery worker and "
                    "answers 202 with a task_id instead of blocking."
                ),
            ),
        ],
        responses={
            200: OpenApiResponse(
                response=SuggestLinksResultSerializer,
                description="The synchronous suggestion run's result.",
            ),
            202: OpenApiResponse(
                response=SuggestLinksDispatchSerializer,
                description="The run was dispatched; poll the task id.",
            ),
            400: OpenApiResponse(description="Invalid scope/scope_artifact_id."),
            403: OpenApiResponse(description="Editor+ in the workspace required."),
            404: OpenApiResponse(description="Workspace not in the caller's tenant."),
            409: OpenApiResponse(
                description=(
                    "PRODUCER_CONTEXT_REQUIRED — the context is neither an "
                    "authorized human workspace writer nor a supported "
                    "agent/API-key producer."
                )
            ),
            502: OpenApiResponse(description="LLM_OUTPUT_INVALID."),
            503: OpenApiResponse(
                description="BROKER_NOT_CONFIGURED — async was requested but no "
                "broker is configured."
            ),
        },
    )
    def post(
        self, request: Request, workspace_id: str, *args: Any, **kwargs: Any
    ) -> Response:
        lang = detect_lang(request)
        try:
            scopes = _parse_scopes(request)
        except ValueError as exc:
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message=str(exc)),
                status=status.HTTP_400_BAD_REQUEST,
            )
        force_async = request.query_params.get("async", "").lower() == "true"
        try:
            if force_async:
                dispatch = TraceabilitySuggestService().suggest_links_async(
                    workspace_id, get_auth_context(request), scopes=scopes
                )
                if isinstance(dispatch, dict):  # BROKER_NOT_CONFIGURED
                    return Response(
                        dispatch, status=status.HTTP_503_SERVICE_UNAVAILABLE
                    )
                return Response(
                    {"task_id": dispatch}, status=status.HTTP_202_ACCEPTED
                )
            result = TraceabilitySuggestService().suggest_links(
                workspace_id, get_auth_context(request), scopes=scopes
            )
            return Response(result.to_dict())
        except NotFoundError as exc:
            return Response(
                build_error_response("NOT_FOUND", lang, message=str(exc)),
                status=status.HTTP_404_NOT_FOUND,
            )
        except PermissionDeniedError as exc:
            return Response(
                build_error_response("PERMISSION_DENIED", lang, message=str(exc)),
                status=status.HTTP_403_FORBIDDEN,
            )
        except ProducerContextRequiredError as exc:
            # Invalid/unsupported service or API-key producer context. An
            # authorized human writer is admitted by the shared policy and
            # reaches the service; this remains fail-closed for every other
            # non-writing context. Must precede ValidationError (subclass).
            return Response(
                build_error_response(
                    "PRODUCER_CONTEXT_REQUIRED", lang, message=str(exc)
                ),
                status=status.HTTP_409_CONFLICT,
            )
        except SuggestLinksResponseError:
            # #1240: an unparseable LLM answer is an expected, structured
            # failure — answer 502 LLM_OUTPUT_INVALID like the other AI routes
            # (never a bare 500), and do not leak the provider text.
            return Response(
                build_error_response("LLM_OUTPUT_INVALID", lang),
                status=status.HTTP_502_BAD_GATEWAY,
            )
        except ValidationError as exc:
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message=str(exc)),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception:
            # Static 500 (CWE-209): the cause is masked in the response, so it
            # must be logged here or it is lost to operators.
            logger.exception(
                "Link suggestion failed for workspace %s", workspace_id
            )
            return Response(
                build_error_response("INTERNAL_SERVER_ERROR", lang),
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class TraceabilitySuggestLinksStatusView(APIView):
    """GET /api/v1/traceability/suggest-links-status/<task_id>/ — #1197.

    Polls the Celery task dispatched by
    ``POST .../traceability/suggest-links/?async=true``. Follows
    ``BundleCompressionStatusView`` / ``ConsistencyStatusView``'s bare-``APIView``
    polling pattern (not a CRUD resource).

    Response shape::

        {"task_id": str,
         "status": "pending"|"running"|"done"|"failed"|"not_found",
         "result": dict|null,   # SuggestLinksResult.to_dict() when done
         "error": str|null}     # worker exception when failed

    Caller-binding (ADR-03): the dispatch records the owning tenant and the
    dispatching ``user_id``. An unknown/expired ``task_id``, a foreign-tenant
    poll, or a same-tenant poll by a different caller all report
    ``status="not_found"`` rather than 403/404, so a probe cannot learn
    "this task_id exists but isn't mine". Polling never re-runs the
    computation and never creates a second job.
    """

    @extend_schema(
        responses={
            200: OpenApiResponse(
                response=SuggestLinksStatusSerializer,
                description=(
                    "The task's state; `result` carries the run's suggestions "
                    "once status='done'."
                ),
            ),
        },
    )
    def get(self, request: Request, task_id: str, *args: Any, **kwargs: Any) -> Response:
        result = TraceabilitySuggestService().get_suggest_links_status(
            task_id, get_auth_context(request)
        )
        return Response(result)


__all__ = [
    "TraceabilitySuggestLinksStatusView",
    "WorkspaceTraceabilitySuggestLinksView",
]

