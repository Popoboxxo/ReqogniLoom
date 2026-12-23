"""
SysEng 2.0 N1 (`architecture.decompose`) REST endpoints — Draft-Staging copilot.

UMSETZUNGSPLAN_SYSENG_2.0.md §3.1 + §4 Phase 4a. Two workspace-scoped,
Bearer-authenticated endpoints, both going exclusively through the Layer-2
``ArchitectureDecomposeService`` facade (ADR-01 — the view only translates
HTTP <-> service call, never touches models/RuleEngine directly):

  POST /api/v1/workspaces/<workspace_id>/architecture/decompose/
       Generate a non-persistent decomposition draft for an ArchitectureElement.
       Body: {element_id, max_breadth?, max_depth?}. Returns the draft for
       review. Nothing is written. 403 when the workspace is minimal-rigor.

  POST /api/v1/workspaces/<workspace_id>/architecture/decompose/commit/
       Persist a reviewed draft in one transaction. Body: {draft}. On success
       returns the created element/requirement/link ids and the verified rule
       set. A draft whose committed result violates ARCH-003/TRACE-P4/P5 is
       rolled back and returns 422 with the offending findings.

Module rationale: mirrors the dedicated-module convention (audit_views.py,
settings_views.py, ...) rather than growing views.py.
"""
from __future__ import annotations

import logging
from typing import Any

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from rest_api.serializers_write_envelope import RuleWarningSerializer

from application.architecture_decompose_service import (
    ArchitectureDecomposeService,
    DecompositionAuditError,
    DecompositionDraft,
    DecompositionLlmTimeoutError,
    DecompositionLlmUnavailableError,
    DecompositionNotAvailableError,
)
from application.base import NotFoundError, PermissionDeniedError, ValidationError
from application.reaction_rules.engine import RULE_BLOCKED, RuleBlocked
from rest_api.auth_enforcer import get_auth_context
from rest_api.serializers import (
    UnknownFieldRejectionMixin,
    build_error_response,
    detect_lang,
)

logger = logging.getLogger(__name__)


class GenerateDraftRequestSerializer(
    UnknownFieldRejectionMixin, serializers.Serializer
):
    """Body of POST .../architecture/decompose/.

    Spec §4 (breaking change): the former ``breadth``/``depth`` target numbers
    are gone. ``max_breadth``/``max_depth`` are optional *upper bounds*; when
    omitted the workspace's ``max_breadth``/``max_depth`` config variables
    apply. No ``max_value`` is declared here — the unconditional ceiling
    (``_ABSOLUTE_MAX_BREADTH``/``_ABSOLUTE_MAX_DEPTH``) is enforced in
    ``ArchitectureDecomposeService.generate_draft`` itself, not in this
    serializer.
    """

    element_id = serializers.UUIDField()
    max_breadth = serializers.IntegerField(required=False, min_value=1)
    max_depth = serializers.IntegerField(required=False, min_value=1)


# ---------------------------------------------------------------------------
# Contract serializers (#1388)
# ---------------------------------------------------------------------------
#
# Contract-only. Both handlers hand ``DecompositionDraft.to_dict()`` /
# ``CommitResult.to_dict()`` straight to ``Response``; these serializers
# transcribe those dicts for the generated document only.


class DraftRequirementSerializer(serializers.Serializer):
    """One proposed derived Requirement (``DraftRequirement``)."""

    title = serializers.CharField()
    description = serializers.CharField(required=False, allow_blank=True)
    rationale = serializers.CharField(required=False, allow_blank=True)


class DraftNodeSerializer(serializers.Serializer):
    """One proposed (ArchitectureElement + derived Requirement) pair."""

    temp_id = serializers.CharField()
    parent_temp_id = serializers.CharField(required=False, allow_null=True)
    title = serializers.CharField()
    description = serializers.CharField(required=False, allow_blank=True)
    element_type = serializers.CharField()
    requirement = DraftRequirementSerializer()


class DecompositionDraftSerializer(serializers.Serializer):
    """``DecompositionDraft.to_dict()`` — the reviewable, non-persistent draft."""

    workspace_id = serializers.CharField()
    root_element_id = serializers.CharField()
    parent_requirement_id = serializers.CharField()
    #: The LLM provider that answered; ``""`` when none was resolvable.
    provider = serializers.CharField(required=False, allow_blank=True)
    #: True when no real provider ran and the content is a fallback.
    degraded = serializers.BooleanField()
    nodes = DraftNodeSerializer(many=True)


class DecompositionCommitRequestSerializer(serializers.Serializer):
    """Body of ``POST .../decompose/commit/`` — the reviewed draft, verbatim.

    Only the envelope is declared here: ``DecompositionDraft.from_dict`` owns
    the nested shape and answers a 400 with the precise violation, so a second
    declaration in this module could only drift from it.
    """

    draft = serializers.DictField()


class DecompositionCommitResultSerializer(serializers.Serializer):
    """``CommitResult.to_dict()`` — what the commit created and verified."""

    committed = serializers.BooleanField()
    root_element_id = serializers.CharField()
    created_element_ids = serializers.ListField(child=serializers.CharField())
    created_requirement_ids = serializers.ListField(child=serializers.CharField())
    created_link_ids = serializers.ListField(child=serializers.CharField())
    verified_rules = serializers.ListField(child=serializers.CharField())
    counts = serializers.DictField(child=serializers.IntegerField())
    warnings = RuleWarningSerializer(many=True, required=False)


class WorkspaceArchitectureDecomposeView(APIView):
    """POST .../architecture/decompose/ — generate a draft (no persistence)."""

    @extend_schema(
        summary="Generate a non-persistent decomposition draft",
        description=(
            "Asks the copilot for a reviewable draft for one ArchitectureElement. "
            "Nothing is written: the returned `nodes` are proposals. Available in "
            "standard/extended rigor only."
        ),
        request=GenerateDraftRequestSerializer,
        responses={
            200: DecompositionDraftSerializer,
            400: OpenApiResponse(description="Invalid body or draft generation failure."),
            403: OpenApiResponse(
                description="Workspace is minimal-rigor, or the caller lacks write access."
            ),
            404: OpenApiResponse(description="Architecture element not found."),
            503: OpenApiResponse(description="LLM provider unavailable."),
            504: OpenApiResponse(description="LLM provider timeout."),
        },
    )
    def post(
        self, request: Request, workspace_id: str, *args: Any, **kwargs: Any
    ) -> Response:
        lang = detect_lang(request)
        ser = GenerateDraftRequestSerializer(data=request.data)
        if not ser.is_valid():
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    details=[
                        {"field": k, "errors": v} for k, v in ser.errors.items()
                    ],
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        data = ser.validated_data
        try:
            draft = ArchitectureDecomposeService().generate_draft(
                get_auth_context(request),
                data["element_id"],
                max_breadth=data.get("max_breadth"),
                max_depth=data.get("max_depth"),
            )
            return Response(draft.to_dict(), status=status.HTTP_200_OK)
        except DecompositionNotAvailableError as exc:
            return Response(
                build_error_response("FEATURE_NOT_ENABLED", lang, message=str(exc)),
                status=status.HTTP_403_FORBIDDEN,
            )
        except NotFoundError as exc:
            return Response(
                build_error_response("NOT_FOUND", lang, message=str(exc)),
                status=status.HTTP_404_NOT_FOUND,
            )
        except ValidationError as exc:
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message=str(exc)),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except PermissionDeniedError as exc:
            return Response(
                build_error_response("PERMISSION_DENIED", lang, message=str(exc)),
                status=status.HTTP_403_FORBIDDEN,
            )
        except DecompositionLlmTimeoutError as exc:
            # Issue #1165: an expected provider timeout is not an internal
            # server error — answer 504 with a stable code and a localised,
            # retry-able message (the view deliberately does NOT echo the raw
            # provider exception; its detail is logged in the service,
            # CWE-209).
            return Response(
                build_error_response(exc.error_code, lang),
                status=status.HTTP_504_GATEWAY_TIMEOUT,
            )
        except DecompositionLlmUnavailableError as exc:
            # Issue #1165: transport failure / open circuit breaker (not a
            # timeout) is an upstream-availability problem → 503.
            return Response(
                build_error_response(exc.error_code, lang),
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except Exception:
            # Static 500 (CWE-209): the cause is masked in the response, so it
            # must be logged here or it is lost to operators.
            logger.exception(
                "Unhandled error in architecture decompose draft for workspace %s",
                workspace_id,
            )
            return Response(
                build_error_response("INTERNAL_SERVER_ERROR", lang),
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class WorkspaceArchitectureDecomposeCommitView(APIView):
    """POST .../architecture/decompose/commit/ — persist a reviewed draft."""

    @extend_schema(
        summary="Commit a reviewed decomposition draft in one transaction",
        description=(
            "Persists the child elements, derived requirements and internal trace "
            "links of a draft. Rolls back entirely (422) when the committed result "
            "violates ARCH-003/TRACE-P4/P5."
        ),
        request=DecompositionCommitRequestSerializer,
        responses={
            201: DecompositionCommitResultSerializer,
            400: OpenApiResponse(description="Body has no 'draft' object, or the draft is malformed."),
            403: OpenApiResponse(
                description="Workspace is minimal-rigor, or the caller lacks write access."
            ),
            404: OpenApiResponse(description="Referenced element/requirement not found."),
            422: OpenApiResponse(
                description="The committed graph failed SE-Auditor verification and was rolled back; `findings` lists the violations."
            ),
        },
    )
    def post(
        self, request: Request, workspace_id: str, *args: Any, **kwargs: Any
    ) -> Response:
        lang = detect_lang(request)
        raw_draft = request.data.get("draft") if isinstance(request.data, dict) else None
        if not isinstance(raw_draft, dict):
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    message="Body must contain a 'draft' object.",
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            draft = DecompositionDraft.from_dict(raw_draft)
            result = ArchitectureDecomposeService().commit_draft(
                get_auth_context(request), draft
            )
            return Response(result.to_dict(), status=status.HTTP_201_CREATED)
        except DecompositionNotAvailableError as exc:
            return Response(
                build_error_response("FEATURE_NOT_ENABLED", lang, message=str(exc)),
                status=status.HTTP_403_FORBIDDEN,
            )
        except DecompositionAuditError as exc:
            # The committed graph failed SE-Auditor verification and was rolled
            # back — 422 with the offending findings so the UI can explain why.
            payload = build_error_response(
                "VALIDATION_ERROR", lang, message=str(exc)
            )
            payload["findings"] = exc.findings
            return Response(payload, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
        except NotFoundError as exc:
            return Response(
                build_error_response("NOT_FOUND", lang, message=str(exc)),
                status=status.HTTP_404_NOT_FOUND,
            )
        except ValidationError as exc:
            blocked = isinstance(exc, RuleBlocked)
            return Response(
                build_error_response(
                    RULE_BLOCKED if blocked else "VALIDATION_ERROR",
                    lang,
                    message=str(exc),
                    details=exc.details if blocked else None,
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except PermissionDeniedError as exc:
            return Response(
                build_error_response("PERMISSION_DENIED", lang, message=str(exc)),
                status=status.HTTP_403_FORBIDDEN,
            )
        except Exception:
            # Static 500 (CWE-209): the cause is masked in the response, so it
            # must be logged here or it is lost to operators.
            logger.exception(
                "Unhandled error in architecture decompose commit for workspace %s",
                workspace_id,
            )
            return Response(
                build_error_response("INTERNAL_SERVER_ERROR", lang),
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


__all__ = [
    "WorkspaceArchitectureDecomposeCommitView",
    "WorkspaceArchitectureDecomposeView",
]
