"""
COMP-RA-001 — DiagramViewSet (REQ-L2-DS-001).

Minimal REST endpoints for Diagram CRUD.

Endpoints:
  GET    /api/v1/diagrams/           — list diagrams (filter by workspace_id)
  POST   /api/v1/diagrams/           — create diagram with initial version
  GET    /api/v1/diagrams/<pk>/      — retrieve diagram details
  PATCH  /api/v1/diagrams/<pk>/      — update diagram (creates new version)
  DELETE /api/v1/diagrams/<pk>/      — delete diagram
  GET    /api/v1/diagrams/<pk>/versions/ — list content revisions chronologically
  GET    /api/v1/diagrams/<pk>/diff/     — field-level diff between two versions
                                            (?from_version=&to_version=)
  GET/POST /api/v1/diagrams/<pk>/transitions/      — workflow transitions (REQ-173)
  GET    /api/v1/diagrams/<pk>/workflow-history/   — workflow audit trail (REQ-173)

REQ-142: versions/diff delegate to ArtifactDiffService (COMP-AS-019), reusing
the same field-level diff computation as the requirement endpoints.

REQ-173: WorkflowTransitionsMixin wires Diagram into the shared lifecycle
machinery. workspace_id is set on creation and stored directly on Diagram
(mirrors Icd); workflow endpoints require a non-null workspace_id.
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
    extend_schema_view,
)
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response

from application.artifact_diff_service import (
    ArtifactDiffService,
    creation_baseline_entry,
)
from application.base import NotFoundError, ValidationError
from application.workspace_context_service import get_tenant, get_user
from application.workspace_service import WorkspaceService
from diagram.models import Diagram, DiagramType, PayloadFormat
from diagram.services import (
    DiagramResult,
    DiagramValidationError,
    create_diagram,
    delete_diagram,
    get_diagram,
    get_diagram_header,
    list_diagrams,
    list_versions,
    update_diagram,
)
from rest_api.auth_enforcer import get_auth_context
from rest_api.mixins.workflow_transitions import WorkflowTransitionsMixin
from rest_api.query_params import parse_workspace_id
from rest_api.serializers import StandardPagination, build_error_response, detect_lang
from rest_api.serializers_write_envelope import (
    transition_response_serializer,
    write_response_serializer,
)
from rest_api.serializers_diagram import (
    ArtifactDiffResponseSerializer,
    ArtifactVersionEntrySerializer,
    DiagramCreateRequestSerializer,
    DiagramResponseSerializer,
    DiagramUpdateRequestSerializer,
    DiagramVersionResponseSerializer,
    WorkflowHistoryEntrySerializer,
    WorkflowTransitionRequestSerializer,
    WorkflowTransitionResultSerializer,
    WorkflowTransitionsResponseSerializer,
)
from rest_api.views import BaseEntityViewSet, _service_error_response
from traceability.exceptions import TraceLinkError

logger = logging.getLogger(__name__)


def _assert_tenant_scoped(diagram: Any, ctx: Any) -> None:
    """Raise ``Diagram.DoesNotExist`` when *diagram* belongs to another tenant.

    H-63: retrieve/partial_update/versions/diff resolved the diagram by pk
    alone. The view-level tenant comparison makes the isolation boundary
    explicit instead of relying only on the thread-local tenant filter of the
    default manager.
    """
    if getattr(diagram, "tenant_id", None) != ctx.tenant_id:
        raise Diagram.DoesNotExist(
            f"Diagram {getattr(diagram, 'id', '?')} not found."
        )


def _caller_may_read_workspace(workspace_id: Any, ctx: Any) -> bool:
    """Return whether *ctx* holds READ in *workspace_id* (H-64).

    ``_diagram_to_dict`` publishes ``workspace_id``/``artifact_id``, so a
    detail route resolving a diagram by pk must not hand those out for a
    workspace the caller has no standing in. Mirrors the fail-closed
    ``_caller_may_read_workspace`` fence of the trace-link detail route.
    A workspace-less legacy Diagram (``None``) has nothing to fence.
    """
    if workspace_id is None:
        return True

    from auth_tenancy.resource_scope import workspace_fence_denial
    from auth_tenancy.services.authorization import AuthorizationService, Operation

    fence = getattr(ctx, "api_key_workspace_ids", ())
    if workspace_fence_denial(fence, workspace_id) is not None:
        return False
    try:
        authz = AuthorizationService()
        roles = authz.active_roles_for(
            user_id=ctx.user_id, workspace_id=workspace_id
        )
    except Exception:  # noqa: BLE001 - hide metadata rather than leak it
        logger.debug("H-64: role lookup failed for workspace=%s", workspace_id, exc_info=True)
        return False
    return authz.decide_access(roles, Operation.READ).allow


def _assert_diagram_readable(diagram: Any, ctx: Any) -> None:
    """Tenant + workspace access check for a pk-addressed Diagram (H-63/H-64)."""
    _assert_tenant_scoped(diagram, ctx)
    if not _caller_may_read_workspace(getattr(diagram, "workspace_id", None), ctx):
        raise Diagram.DoesNotExist(f"Diagram {getattr(diagram, 'id', '?')} not found.")



@extend_schema_view(
    # ``transitions`` serves GET and POST from one action; each method needs
    # its own response shape, so it gets one scoped decorator per verb.
    transitions=(
        extend_schema(
            methods=["GET"],
            summary="Read the Diagram's workflow state and allowed transitions",
            responses={
                200: WorkflowTransitionsResponseSerializer,
                403: OpenApiResponse(description="No access to the Diagram."),
                404: OpenApiResponse(
                    description="Diagram not found / no workspace assigned."
                ),
            },
        ),
        extend_schema(
            methods=["POST"],
            summary="Perform a gated Diagram workflow transition",
            request=WorkflowTransitionRequestSerializer,
            responses={
                200: transition_response_serializer(
                    "DiagramTransitionResponseSerializer"
                ),
                400: OpenApiResponse(description="target_state missing or malformed revision assertion."),
                403: OpenApiResponse(description="Transition not permitted."),
                404: OpenApiResponse(
                    description="Diagram not found / no workspace assigned."
                ),
                409: OpenApiResponse(description="Stale workflow revision (expected_version)."),
            },
        ),
    ),
    reactivate=extend_schema(
        summary="Reactivate a soft-deleted Diagram",
        request=None,
        responses={
            200: transition_response_serializer(
                "DiagramReactivateResponseSerializer"
            ),
            400: OpenApiResponse(description="Diagram is not currently outdated."),
            403: OpenApiResponse(description="Write role required."),
            404: OpenApiResponse(description="Diagram not found / no workspace assigned."),
        },
    ),
    workflow_history=extend_schema(
        summary="Read the Diagram's workflow audit trail",
        responses={
            200: WorkflowHistoryEntrySerializer(many=True),
            403: OpenApiResponse(description="No access to the Diagram."),
            404: OpenApiResponse(description="Diagram not found / no workspace assigned."),
        },
    ),
)
class DiagramViewSet(WorkflowTransitionsMixin, BaseEntityViewSet):
    """REST ViewSet for Diagram CRUD operations.

    REQ-173: transitions/ and workflow-history/ via WorkflowTransitionsMixin,
    same lifecycle machinery as Icd/Requirement/... Diagram.workspace_id is
    nullable (migration 0005, Expand phase) — existing rows predate workspace
    scoping and are backfilled separately, so workflow access is only
    available once a diagram has a workspace assigned (see
    _resolve_workflow_target below).

    SA-20: no dedicated DRF serializer exists for the ``name``/``description``
    fields (create()/partial_update() build the DiagramManager DTO by hand),
    so ``serializer_class`` stays unset and those two narrative fields are
    named explicitly via ``free_text_extra_fields`` instead — the same seam
    FreeTextSanitizationMixin uses for serializer-declared free text.
    ``content`` is deliberately excluded: it is a structured Mermaid/JSON
    payload (validated by DiagramValidationError), not user prose, and
    legitimate Mermaid syntax (e.g. ``<br/>`` in node labels) would trip the
    HTML-markup guard. No preset feature key for diagram endpoints exists yet
    in presets.registry.FEATURE_KEYS, so preset_endpoint_key stays "" (gate
    always passes) — same as every other non-Baseline BaseEntityViewSet.
    """

    pagination_class = StandardPagination
    workflow_item_type = "Diagram"
    free_text_extra_fields = ("name", "description")

    # -- helpers -----------------------------------------------------------

    @property
    def paginator(self) -> StandardPagination:
        if not hasattr(self, "_paginator"):
            self._paginator = self.pagination_class()
        return self._paginator

    def _paginate(self, request: Request, data: list) -> Response:
        page = self.paginator.paginate_queryset(data, request, view=self)
        if page is not None:
            return self.paginator.get_paginated_response(page)
        return Response(data)

    def _resolve_tenant(self, request: Request) -> Any:
        ctx = get_auth_context(request)
        return get_tenant(tenant_id=ctx.tenant_id)

    def _resolve_user(self, request: Request) -> Any | None:
        ctx = get_auth_context(request)
        return get_user(user_id=ctx.user_id)

    def _diagram_to_dict(self, diagram: Diagram) -> dict[str, Any]:
        # #1374: a Diagram is a TraceLink endpoint through its backing Artifact
        # (``Diagram.artifact``), never through ``Diagram.id`` — both link
        # endpoints are resolved to Artifact ids. Without publishing that id the
        # client had no way to link a diagram. ``global_uuid`` carries the same
        # value under the identity name Requirement/Glossary use (#1261/#1270).
        # ``None`` for a workspace-less legacy Diagram: ``Artifact.workspace``
        # is not nullable, so such a row can never have a backing Artifact.
        artifact_id = str(diagram.artifact_id) if diagram.artifact_id else None
        return {
            "id": str(diagram.id),
            "name": diagram.name,
            "diagram_type": diagram.diagram_type,
            "description": diagram.description,
            "workspace_id": str(diagram.workspace_id) if diagram.workspace_id else None,
            "artifact_id": artifact_id,
            "global_uuid": artifact_id,
            # Task 28c-2: was the current DiagramVersion UUID; that row no
            # longer exists, so this is the revision number instead.
            "current_revision": diagram.current_revision,
            "created_at": diagram.created_at.isoformat() if diagram.created_at else None,
            "version_count": diagram.current_revision,
        }

    # -- workflow (REQ-173) --------------------------------------------------

    def _resolve_workflow_target(self, pk: str, ctx: Any) -> tuple[UUID, UUID]:
        """Resolve the Diagram identified by *pk* to (item_id, workspace_id).

        Diagram stores workspace_id directly (see _diagram_to_dict), mirroring
        the Icd pattern. workspace_id is nullable for pre-existing rows
        (migration 0005, Expand phase) — those are backfilled separately, so
        workflow transitions are only available once a diagram has a
        workspace assigned.
        """
        try:
            diagram = get_diagram_header(UUID(pk), ctx.tenant_id)
        except Diagram.DoesNotExist as exc:
            raise NotFoundError(str(exc)) from exc
        if diagram.workspace_id is None:
            raise NotFoundError(
                f"Diagram {diagram.id} has no workspace assigned; workflow unavailable"
            )
        return diagram.id, diagram.workspace_id

    # -- list --------------------------------------------------------------

    @extend_schema(
        operation_id="diagrams_list",
        description="List diagrams, filtered by ``workspace_id``. Explicit list id (#1388).",
        parameters=[
            OpenApiParameter(
                "workspace_id",
                type=str,
                location=OpenApiParameter.QUERY,
                required=True,
                description="Restrict the list to one workspace (required).",
            ),
        ],
        responses={
            200: DiagramResponseSerializer(many=True),
            400: OpenApiResponse(description="workspace_id is not a valid UUID."),
            401: OpenApiResponse(description="No valid credential."),
        },
    )
    def list(self, request: Request, **kwargs: Any) -> Response:
        """GET /api/v1/diagrams/ — list diagrams, filtered by workspace_id."""
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            workspace_id, error = parse_workspace_id(
                request.query_params.get("workspace_id"),
                lang,
            )
            if error is not None:
                return error
            # Tenant-scoped query filtered by workspace_id (ADR-01: via facade)
            diagrams = list_diagrams(
                workspace_id=workspace_id,
                tenant_id=ctx.tenant_id,
            )
            serialized = [self._diagram_to_dict(d) for d in diagrams]
            return self._paginate(request, serialized)
        except Exception:
            logger.exception("GET /diagrams/ list failed")
            return Response(
                build_error_response("INTERNAL_SERVER_ERROR", lang),
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    # -- create ------------------------------------------------------------

    @extend_schema(
        summary="Create a diagram with its initial version",
        request=DiagramCreateRequestSerializer,
        responses={
            201: write_response_serializer(
                "DiagramCreateResponseSerializer", DiagramResponseSerializer
            ),
            400: OpenApiResponse(
                description=(
                    "name or workspace_id missing, workspace_id not a valid "
                    "UUID, or payload fails type validation."
                )
            ),
        },
    )
    def create(self, request: Request, **kwargs: Any) -> Response:
        """POST /api/v1/diagrams/ — create a new diagram with initial version."""
        lang = detect_lang(request)
        try:
            name = request.data.get("name")
            diagram_type = request.data.get("diagram_type", DiagramType.BLOCK)
            payload_format = request.data.get("payload_format", PayloadFormat.JSON)
            content = request.data.get("content", "{}")
            description = request.data.get("description", "")

            if not name or not str(name).strip():
                return Response(
                    build_error_response("VALIDATION_ERROR", lang, message="name is required"),
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # F1.2-T2 (#1374): workspace_id is required. A Diagram is a
            # TraceLink endpoint only through its backing Artifact, and
            # ``Artifact.workspace`` is not nullable — a workspace-less Diagram
            # could never be linked or baselined. Same helper as ``list()``, so
            # missing and malformed are distinguished (#460).
            workspace_id, error = parse_workspace_id(
                request.data.get("workspace_id"),
                lang,
            )
            if error is not None:
                return error

            # The id must also *resolve* in the caller's tenant. parse_workspace_id
            # only proves it is a well-formed UUID: the nil UUID a client sends
            # when no workspace is selected would otherwise reach create_diagram
            # and only blow up later in the outbox event's tenant resolution
            # (UnresolvedTenantError -> HTTP 500). Mirror the preferences read
            # path: resolve through WorkspaceService before anything is written.
            ctx = get_auth_context(request)
            try:
                WorkspaceService().get_workspace(workspace_id, ctx)
            except NotFoundError:
                return Response(
                    build_error_response(
                        "VALIDATION_ERROR", lang, message="workspace_id is required"
                    ),
                    status=status.HTTP_400_BAD_REQUEST,
                )

            tenant = self._resolve_tenant(request)
            user = self._resolve_user(request)

            diagram = create_diagram(
                name=str(name).strip(),
                diagram_type=str(diagram_type),
                payload_format=str(payload_format),
                content=str(content),
                tenant=tenant,
                description=str(description),
                created_by=user,
                workspace_id=workspace_id,
                ctx=ctx,
            )
            return Response(
                self._diagram_to_dict(diagram),
                status=status.HTTP_201_CREATED,
            )
        except ValidationError as exc:
            return _service_error_response(exc, lang)
        except DiagramValidationError as exc:
            # REQ-L3-DV-001/CR-02: payload failed type-specific validation
            # (e.g. type=block without 'nodes') — fail cleanly with 400
            # instead of leaking as an unhandled 500.
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message=str(exc)),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except TraceLinkError as exc:
            # M4 (Codeberg #353 final review): a node_graph payload's
            # artifact_ref reconciliation can raise TraceLinkError (e.g. a
            # workspace-less legacy Diagram) — this is a client-input
            # problem, not a server fault, so it maps to 400 the same as
            # DiagramValidationError above rather than falling through to
            # the generic 500 handler below.
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message=str(exc)),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception:
            logger.exception("POST /diagrams/ create failed")
            return Response(
                build_error_response("INTERNAL_SERVER_ERROR", lang),
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    # -- retrieve ----------------------------------------------------------

    @extend_schema(
        summary="Read one diagram with its current payload",
        responses={
            200: DiagramResponseSerializer,
            404: OpenApiResponse(description="Diagram not found."),
        },
    )
    def retrieve(self, request: Request, pk: str, **kwargs: Any) -> Response:
        """GET /api/v1/diagrams/<pk>/ — get diagram details with version info."""
        lang = detect_lang(request)
        try:
            result: DiagramResult = get_diagram(diagram_id=UUID(pk))
            diagram = result.diagram
            version = result.version
            # H-63/H-64: a pk-addressed read must stay inside the caller's
            # tenant and workspace before workspace_id/artifact_id are emitted.
            _assert_diagram_readable(diagram, get_auth_context(request))
            # #1374: the header projection (including ``artifact_id`` /
            # ``global_uuid``) is shared with list/create; the detail payload
            # is that projection plus the current version's content.
            payload = self._diagram_to_dict(diagram)
            payload.update({
                "payload_format": version.payload_format if version else None,
                "content": version.payload if version else None,
                "version_number": version.version_number if version else None,
            })
            return Response(payload)
        except Diagram.DoesNotExist:
            return Response(
                build_error_response("NOT_FOUND", lang),
                status=status.HTTP_404_NOT_FOUND,
            )
        except Exception:
            logger.exception("GET /diagrams/%s/ retrieve failed", pk)
            return Response(
                build_error_response("INTERNAL_SERVER_ERROR", lang),
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    # -- partial_update ----------------------------------------------------

    @extend_schema(
        summary="Append a new diagram version",
        request=DiagramUpdateRequestSerializer,
        responses={
            200: write_response_serializer(
                "DiagramUpdateResponseSerializer", DiagramVersionResponseSerializer
            ),
            400: OpenApiResponse(
                description="payload_format/content missing or payload fails type validation."
            ),
            404: OpenApiResponse(description="Diagram not found."),
        },
    )
    def partial_update(self, request: Request, pk: str, **kwargs: Any) -> Response:
        """PATCH /api/v1/diagrams/<pk>/ — update diagram (creates new version)."""
        lang = detect_lang(request)
        try:
            payload_format = request.data.get("payload_format")
            content = request.data.get("content")

            if not payload_format or not content:
                return Response(
                    build_error_response("VALIDATION_ERROR", lang, message="payload_format and content are required"),
                    status=status.HTTP_400_BAD_REQUEST,
                )

            user = self._resolve_user(request)
            # H-63: the pk-addressed write resolves the row tenant-scoped
            # before any version is appended.
            ctx = get_auth_context(request)
            get_diagram_header(UUID(pk), ctx.tenant_id)
            new_version = update_diagram(
                diagram_id=UUID(pk),
                payload_format=str(payload_format),
                content=str(content),
                modified_by=user,
                ctx=ctx,
            )
            return Response({
                "version_number": new_version.version_number,
                "payload_format": new_version.payload_format,
                "content": new_version.payload,
            })
        except Diagram.DoesNotExist:
            return Response(
                build_error_response("NOT_FOUND", lang),
                status=status.HTTP_404_NOT_FOUND,
            )
        except ValidationError as exc:
            return _service_error_response(exc, lang)
        except DiagramValidationError as exc:
            # Same validation-before-persistence contract as create() (CR-02).
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message=str(exc)),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except TraceLinkError as exc:
            # M4 (Codeberg #353 final review): see create()'s identical
            # handler above — a workspace-less legacy Diagram's node_graph
            # artifact_ref reconciliation is a client-input problem (400),
            # not a server fault (500).
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message=str(exc)),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception:
            logger.exception("PATCH /diagrams/%s/ update failed", pk)
            return Response(
                build_error_response("INTERNAL_SERVER_ERROR", lang),
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    # -- destroy -----------------------------------------------------------

    @extend_schema(
        summary="Delete a diagram and all its versions",
        responses={
            204: OpenApiResponse(response=None, description="Deleted; no body."),
            404: OpenApiResponse(description="Diagram not found."),
        },
    )
    def destroy(self, request: Request, pk: str, **kwargs: Any) -> Response:
        """DELETE /api/v1/diagrams/<pk>/ — delete a diagram and all versions."""
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            delete_diagram(UUID(pk), ctx.tenant_id, ctx=ctx)
            return Response(status=status.HTTP_204_NO_CONTENT)
        except Diagram.DoesNotExist:
            return Response(
                build_error_response("NOT_FOUND", lang),
                status=status.HTTP_404_NOT_FOUND,
            )
        except ValidationError as exc:
            return _service_error_response(exc, lang)
        except Exception:
            logger.exception("DELETE /diagrams/%s/ destroy failed", pk)
            return Response(
                build_error_response("INTERNAL_SERVER_ERROR", lang),
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    # -- versions (REQ-142) -------------------------------------------------

    @extend_schema(
        summary="List the diagram's content revisions (oldest first)",
        responses={
            200: ArtifactVersionEntrySerializer(many=True),
            404: OpenApiResponse(description="Diagram not found."),
        },
    )
    @action(detail=True, methods=["get"], url_path="versions")
    def versions(self, request: Request, pk: str, **kwargs: Any) -> Response:
        """GET /api/v1/diagrams/<pk>/versions/ — list revisions chronologically.

        REQ-142: delegates to ArtifactDiffService (COMP-AS-019). Task 29
        (Milestone M5): routes through the generic ``list_versions`` — a
        diagram with no backing Artifact (workspace-less legacy row) has no
        recorded history, so the creation baseline is the only entry.
        """
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            diagram_result: DiagramResult = get_diagram(diagram_id=UUID(pk))
            # H-63/H-64: tenant + workspace fence before any revision is read.
            _assert_diagram_readable(diagram_result.diagram, ctx)

            diff_svc = ArtifactDiffService()
            if diagram_result.diagram.artifact_id is None:
                result = [creation_baseline_entry()]
            else:
                result = diff_svc.list_versions(
                    diagram_result.diagram.artifact_id, ctx
                )
            return Response(result)
        except Diagram.DoesNotExist:
            return Response(
                build_error_response("NOT_FOUND", lang),
                status=status.HTTP_404_NOT_FOUND,
            )
        except NotFoundError as exc:
            return Response(
                build_error_response("NOT_FOUND", lang, message=str(exc)),
                status=status.HTTP_404_NOT_FOUND,
            )
        except Exception:
            logger.exception("GET /diagrams/%s/versions/ failed", pk)
            return Response(
                build_error_response("INTERNAL_SERVER_ERROR", lang),
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    # -- diff (REQ-142) ------------------------------------------------------

    @extend_schema(
        summary="Field-level diff between two diagram versions",
        parameters=[
            OpenApiParameter(
                "from_version",
                type=int,
                location=OpenApiParameter.QUERY,
                default=0,
                description="Source revision; 0 is the creation baseline.",
            ),
            OpenApiParameter(
                "to_version",
                type=int,
                location=OpenApiParameter.QUERY,
                description="Target revision; defaults to the current one.",
            ),
        ],
        responses={
            200: ArtifactDiffResponseSerializer,
            400: OpenApiResponse(description="from_version/to_version not integers."),
            404: OpenApiResponse(description="Diagram or requested version not found."),
        },
    )
    @action(detail=True, methods=["get"], url_path="diff")
    def diff(self, request: Request, pk: str, **kwargs: Any) -> Response:
        """GET /api/v1/diagrams/<pk>/diff/?from_version=0&to_version=2

        REQ-142: Structured field-level diff between two content revisions.
        Delegates to ArtifactDiffService (COMP-AS-019); reuses the same
        diff computation as the requirement diff endpoint.
        """
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            diagram_id = UUID(pk)

            try:
                result: DiagramResult = get_diagram(diagram_id=diagram_id)
                # H-63/H-64: tenant + workspace fence before diffing revisions.
                _assert_diagram_readable(result.diagram, ctx)
            except Diagram.DoesNotExist:
                return Response(
                    build_error_response("NOT_FOUND", lang),
                    status=status.HTTP_404_NOT_FOUND,
                )
            default_to_version = (
                result.version.version_number if result.version else 0
            )

            from_version = int(request.query_params.get("from_version", "0"))
            to_version = int(
                request.query_params.get("to_version", str(default_to_version))
            )

            if result.diagram.artifact_id is None:
                # Workspace-less legacy row: no backing Artifact, so no
                # recorded history to diff against (Task 28c-2).
                raise NotFoundError(
                    f"Version {to_version} not available for diagram {diagram_id}"
                )

            result = ArtifactDiffService().diff(
                artifact_id=result.diagram.artifact_id,
                from_version=from_version,
                to_version=to_version,
                ctx=ctx,
            )
            return Response(result)
        except NotFoundError as exc:
            return Response(
                build_error_response("NOT_FOUND", lang, message=str(exc)),
                status=status.HTTP_404_NOT_FOUND,
            )
        except ValueError as exc:
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message=str(exc)),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception:
            logger.exception("GET /diagrams/%s/diff/ failed", pk)
            return Response(
                build_error_response("INTERNAL_SERVER_ERROR", lang),
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
