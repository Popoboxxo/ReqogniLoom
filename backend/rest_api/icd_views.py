"""
COMP-RA-001 — IcdViewSet (REQ-L2-ICD-001, REQ-L2-ICD-002).

Minimal REST endpoints for Interface Control Document (ICD) CRUD.

Endpoints:
  GET    /api/v1/icds/                                  — list ICDs (filter by workspace_id)
  POST   /api/v1/icds/                                  — create ICD with initial version
  GET    /api/v1/icds/<pk>/                             — retrieve ICD details
  PATCH  /api/v1/icds/<pk>/                             — update ICD (creates new version)
  DELETE /api/v1/icds/<pk>/                             — delete ICD

Structured interface parameters (REQ-L2-ICD-002, COMP-ICD-001):
  GET    /api/v1/icds/<pk>/parameters/?version=<n>      — list parameters (default: current revision)
  POST   /api/v1/icds/<pk>/parameters/                  — create a parameter (body: version=<n>, current revision only)
  PATCH  /api/v1/icds/<pk>/parameters/<parameter_id>/   — update a parameter
  DELETE /api/v1/icds/<pk>/parameters/<parameter_id>/   — delete a parameter

Datenmodell-Konsolidierung Task 28c-2: ``IcdParameter`` rows belong to the ICD,
not to one of its revisions (they always were mutable in place — the FK to
``IcdVersion`` never actually froze them). ``?version=<n>`` therefore no longer
selects a live row set. It is still honoured rather than ignored or rejected,
because ignoring it would answer a question about revision N with revision
"current"'s data:

  * ``?version=`` absent, or equal to the ICD's current revision -> the live
    ``IcdParameter`` rows, exactly as before.
  * an older revision -> the by-value ``parameters_snapshot`` recorded in that
    revision's ``ArtifactVersion`` payload, served read-only (``id`` is null,
    there is no live row behind it).
  * an older revision recorded *before* this cut-over, whose payload predates
    ``parameters_snapshot`` -> 404 with an explicit message. Its parameter set
    was genuinely never captured, and an empty list would be a lie.
  * a revision that does not exist -> 404, as before.

POST rejects a ``version`` other than the current revision with 400: a
parameter can only be added to the contract that is live.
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
from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response

from application.artifact_attribute_gateway import artifact_system_fields
from application.artifact_diff_service import (
    ArtifactDiffService,
    creation_baseline_entry,
)
from application.base import NotFoundError, PermissionDeniedError, ValidationError
from application.workspace_context_service import get_tenant, get_user
from icd.models import Icd, IcdDirection, IcdParameter, IcdRevision
from icd.services import (
    IcdConflictError,
    IcdCreateDTO,
    IcdParameterCreateDTO,
    IcdParameterNotFoundError,
    IcdParameterUpdateDTO,
    IcdPgVectorUnavailableError,
    IcdUpdateDTO,
    create_icd,
    create_icd_parameter,
    delete_icd,
    delete_icd_parameter,
    find_similar_icds,
    get_icd,
    get_icd_history,
    list_icd_parameters,
    list_icds,
    reactivate_icd,
    update_icd,
    update_icd_parameter,
)
from rest_api.auth_enforcer import get_auth_context
from rest_api.mixins.workflow_transitions import WorkflowTransitionsMixin
from rest_api.query_params import (
    parse_change_reason,
    parse_include_deleted,
    parse_workspace_id,
)
from rest_api.serializers import (
    IcdParameterSerializer,
    StandardPagination,
    build_error_response,
    detect_lang,
    reject_unknown_fields,
)
from rest_api.serializers_common import ActorValueField
from rest_api.serializers_write_envelope import (
    transition_response_serializer,
    write_response_serializer,
)
from rest_api.serializers_diagram import (
    ArtifactDiffResponseSerializer,
    ArtifactVersionEntrySerializer,
    WorkflowHistoryEntrySerializer,
    WorkflowTransitionRequestSerializer,
    WorkflowTransitionResultSerializer,
    WorkflowTransitionsResponseSerializer,
)
from rest_api.views import _SYSTEM_FIELD_NAMES, BaseEntityViewSet, _service_error_response
from application.reaction_rules.writes import (
    rule_write,
    sent_names,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Contract serializers (#1388)
# ---------------------------------------------------------------------------
#
# Contract-only. ``IcdViewSet`` deliberately has no ``serializer_class`` (SA-20:
# ``create``/``partial_update`` hand-build the IcdCreateDTO/IcdUpdateDTO and
# every projection is a hand-built dict), and that stays exactly as it is —
# these serializers transcribe those dicts for the generated document only.
# The version/diff/workflow envelopes are shared with the Diagram surface and
# live in ``rest_api.serializers_diagram``.

class IcdSerializer(serializers.Serializer):
    """List projection of one ICD (``_icd_to_dict``)."""

    id = serializers.CharField()
    name = serializers.CharField()
    workspace_id = serializers.CharField()
    source_element_id = serializers.CharField()
    target_element_id = serializers.CharField()
    #: The backing Artifact id — the id a TraceLink endpoint is addressed by
    #: (#1075). ``null`` for a row with no artifact.
    artifact_id = serializers.CharField(required=False, allow_null=True)
    status = serializers.CharField()
    custom_fields = serializers.DictField(required=False)
    current_revision = serializers.IntegerField(required=False, allow_null=True)
    created_at = serializers.CharField(required=False, allow_null=True)


    # Artifact-level system fields (``**artifact_system_fields(icd)``): Actor
    # references (`owner`/`reporter`) or `null`, plus a plain `priority`.
    owner = serializers.JSONField(required=False, allow_null=True)
    reporter = serializers.JSONField(required=False, allow_null=True)
    priority = serializers.CharField(required=False, allow_blank=True)


class IcdListResponseSerializer(serializers.Serializer):
    """``StandardPagination`` envelope of ``GET /icds/``."""

    count = serializers.IntegerField()
    next = serializers.CharField(required=False, allow_null=True)
    previous = serializers.CharField(required=False, allow_null=True)
    page_size = serializers.IntegerField(required=False)
    max_page_size = serializers.IntegerField(required=False)
    results = IcdSerializer(many=True)


class IcdDetailSerializer(serializers.Serializer):
    """Detail projection of one ICD (``_icd_detail_to_dict``)."""

    id = serializers.CharField()
    name = serializers.CharField()
    workspace_id = serializers.CharField()
    source_element_id = serializers.CharField()
    target_element_id = serializers.CharField()
    artifact_id = serializers.CharField(required=False, allow_null=True)
    version = serializers.IntegerField()
    direction = serializers.CharField()
    interface_type = serializers.CharField(required=False, allow_blank=True)
    semantic_description = serializers.CharField(required=False, allow_blank=True)
    preconditions = serializers.ListField(child=serializers.CharField(), required=False)
    postconditions = serializers.ListField(child=serializers.CharField(), required=False)
    invariants = serializers.ListField(child=serializers.CharField(), required=False)
    status = serializers.CharField()
    custom_fields = serializers.DictField(required=False)
    created_at = serializers.CharField(required=False, allow_null=True)


    owner = serializers.JSONField(required=False, allow_null=True)
    reporter = serializers.JSONField(required=False, allow_null=True)
    priority = serializers.CharField(required=False, allow_blank=True)


class IcdCreateRequestSerializer(serializers.Serializer):
    """Body of ``POST /icds/`` (``_ICD_CREATE_FIELDS``, key-by-key).

    No ``UnknownFieldRejectionMixin`` here on purpose: the handler enforces the
    allowed key set through ``reject_unknown_fields`` and keeps answering the
    project error envelope for a stray key.
    """

    name = serializers.CharField()
    workspace_id = serializers.UUIDField()
    source_element_id = serializers.UUIDField()
    target_element_id = serializers.UUIDField()
    direction = serializers.CharField(required=False)
    # #2352: free text (a comma is ordinary text); the bound mirrors
    # ContractValidator.INTERFACE_TYPE_MAX_LENGTH and the DB column.
    interface_type = serializers.CharField(
        required=False, allow_blank=True, max_length=128
    )
    semantic_description = serializers.CharField(required=False, allow_blank=True)
    preconditions = serializers.ListField(child=serializers.CharField(), required=False)
    postconditions = serializers.ListField(child=serializers.CharField(), required=False)
    invariants = serializers.ListField(child=serializers.CharField(), required=False)
    custom_fields = serializers.DictField(required=False)
    status = serializers.CharField(required=False)
    owner = ActorValueField(required=False, allow_null=True)
    reporter = ActorValueField(required=False, allow_null=True)
    priority = serializers.CharField(required=False, allow_blank=True)


class IcdUpdateRequestSerializer(serializers.Serializer):
    """Body of ``PATCH /icds/{id}/`` (``_ICD_UPDATE_FIELDS``, key-by-key)."""

    name = serializers.CharField(required=False)
    direction = serializers.CharField(required=False)
    # #2352: see IcdCreateRequestSerializer.interface_type.
    interface_type = serializers.CharField(
        required=False, allow_blank=True, max_length=128
    )
    semantic_description = serializers.CharField(required=False, allow_blank=True)
    preconditions = serializers.ListField(child=serializers.CharField(), required=False)
    postconditions = serializers.ListField(child=serializers.CharField(), required=False)
    invariants = serializers.ListField(child=serializers.CharField(), required=False)
    custom_fields = serializers.DictField(required=False)
    status = serializers.CharField(required=False)
    owner = ActorValueField(required=False, allow_null=True)
    reporter = ActorValueField(required=False, allow_null=True)
    priority = serializers.CharField(required=False, allow_blank=True)


class IcdCreateResponseSerializer(serializers.Serializer):
    """Body of ``POST /icds/`` — the created ICD's header."""

    id = serializers.CharField()
    name = serializers.CharField()
    workspace_id = serializers.CharField()
    source_element_id = serializers.CharField()
    target_element_id = serializers.CharField()
    version = serializers.IntegerField()
    status = serializers.CharField()
    custom_fields = serializers.DictField(required=False)
    created_at = serializers.CharField(required=False, allow_null=True)


    owner = serializers.JSONField(required=False, allow_null=True)
    reporter = serializers.JSONField(required=False, allow_null=True)
    priority = serializers.CharField(required=False, allow_blank=True)


class IcdUpdateResponseSerializer(serializers.Serializer):
    """Body of ``PATCH /icds/{id}/`` — the newly appended revision's header."""

    id = serializers.CharField()
    name = serializers.CharField()
    version = serializers.IntegerField()
    direction = serializers.CharField(required=False, allow_null=True)
    status = serializers.CharField()
    custom_fields = serializers.DictField(required=False)


    owner = serializers.JSONField(required=False, allow_null=True)
    reporter = serializers.JSONField(required=False, allow_null=True)
    priority = serializers.CharField(required=False, allow_blank=True)


class IcdParameterListResponseSerializer(serializers.Serializer):
    """``StandardPagination`` envelope of ``GET /icds/{id}/parameters/``.

    ``id`` is ``null`` for an entry served from a historical
    ``parameters_snapshot`` — such an entry is a recorded value, not a row that
    can still be addressed (see the module docstring). That is the one place
    this differs from :class:`rest_api.serializers.IcdParameterSerializer`,
    which is why the request bodies reuse that serializer while this envelope
    documents the nullability.
    """

    count = serializers.IntegerField()
    next = serializers.CharField(required=False, allow_null=True)
    previous = serializers.CharField(required=False, allow_null=True)
    page_size = serializers.IntegerField(required=False)
    max_page_size = serializers.IntegerField(required=False)
    results = IcdParameterSerializer(many=True)


class IcdSimilarHitSerializer(serializers.Serializer):
    """One ``GET /icds/{id}/similar/`` hit (``find_similar_icds``)."""

    icd_id = serializers.CharField()
    name = serializers.CharField()
    interface_type = serializers.CharField(required=False, allow_blank=True)
    version_number = serializers.IntegerField(required=False, allow_null=True)
    similarity_score = serializers.FloatField()


#: Request keys ``IcdViewSet.create()`` reads off ``request.data`` (#851).
#: Icd has no dedicated DRF serializer — the handler hand-builds an
#: ``IcdCreateDTO`` — so the allowed set is declared here and enforced through
#: ``reject_unknown_fields``. ``owner``/``reporter``/``priority`` are read by
#: ``_apply_artifact_system_fields``; ``custom_fields`` is handled by the
#: attribute-definition guard.
_ICD_CREATE_FIELDS: frozenset[str] = frozenset(
    {
        "name",
        "workspace_id",
        "source_element_id",
        "target_element_id",
        "direction",
        "interface_type",
        "semantic_description",
        "preconditions",
        "postconditions",
        "invariants",
        "custom_fields",
        "status",
        *_SYSTEM_FIELD_NAMES,
    }
)

#: Request keys ``IcdViewSet.partial_update()`` accepts. ``name`` is a real
#: header field and is applied by ``IcdManager.update_icd`` (#2435); ``status``
#: is a declared (read-only) field on every artifact serializer, so the mixin
#: would accept it there too — an echo must not start failing here.
_ICD_UPDATE_FIELDS: frozenset[str] = frozenset(
    {
        "name",
        "direction",
        "interface_type",
        "semantic_description",
        "preconditions",
        "postconditions",
        "invariants",
        "custom_fields",
        "status",
        *_SYSTEM_FIELD_NAMES,
    }
)


class IcdRevisionNotFoundError(LookupError):
    """A requested ICD contract revision cannot be served.

    Replaces the ``IcdVersion.DoesNotExist`` this module used to raise, now
    that contract revisions are ``ArtifactVersion`` snapshots rather than rows
    of a dedicated table (Task 28c-2). Its messages only ever echo the id or
    revision number the caller itself supplied, which is why it is in
    ``_CLIENT_SAFE_EXCEPTIONS`` below.
    """


def _internal_error(lang: str, context: str) -> Response:
    """500 response that logs the real cause and returns only a static message.

    fix #108 / SYSTEMAUDIT-2026-08-27 finding B (CWE-209). Every endpoint in
    this module wraps its whole body in a bare ``except Exception`` and used to
    hand the caller ``str(exc)``. On this code path ``exc`` is by definition an
    exception no typed handler above claimed — ``IntegrityError``,
    ``ProgrammingError``, ``KeyError``, a pgvector/DB driver error — and its
    ``str()`` routinely carries SQL fragments, table and column names or
    constraint names.

    The project's established policy (``rest_api.views._service_error_response``,
    ``mcp_server.tools.base.BaseToolGroup.execute_tool``) is to forward the
    message only for explicitly mapped, safe-to-surface exception types and to
    replace everything else with the canonical message for the error code.
    Passing no ``message`` makes ``build_error_response`` fall back to exactly
    that canonical, localised text.

    Must be called from inside an ``except`` block: ``logger.exception`` reads
    the active exception from ``sys.exc_info()``.
    """
    logger.exception("Unhandled error in ICD endpoint '%s'", context)
    return Response(
        build_error_response("INTERNAL_SERVER_ERROR", lang),
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


#: Exception types whose ``str()`` this module is allowed to forward to a client
#: (SA-03, issue #697). Membership is tested by **exact type**, never
#: ``isinstance`` — deliberately, and this is the whole point of the list:
#: ``except ValueError`` also catches ``json.JSONDecodeError``,
#: ``UnicodeDecodeError`` and every third-party ``ValueError`` subclass, whose
#: messages carry raw input fragments, byte offsets and library internals.
#: Exact-type matching is the same mechanism ``rest_api.views``
#: ``_service_error_response`` uses (``_EXC_TO_CODE.get(type(exc))``).
#:
#: Every type listed here is only ever raised from ``backend/icd/`` with a
#: hand-written message that contains nothing but text the caller already
#: supplied (an id it passed, a field name it sent):
#:   ValueError                 — icd_manager / icd_parameter_service validation
#:                                (#104 contract: the client needs this text to
#:                                know *which* field it got wrong), plus the
#:                                harmless ``UUID(pk)`` / ``int(version)`` parse
#:                                errors that echo the caller's own input.
#:   Icd.DoesNotExist,          — "<Model> <id> not found"
#:   IcdRevisionNotFoundError
#:   IcdParameterNotFoundError
#:
#: Notably **absent**: ``IcdPgVectorUnavailableError``. Its messages name the
#: backing technology ("pgvector extension not available") — infrastructure
#: disclosure is exactly what CWE-209 is about, and the client can do nothing
#: with it. It becomes the canonical 503 text; the operator reads the log.
_CLIENT_SAFE_EXCEPTIONS: frozenset[type] = frozenset(
    {
        ValueError,
        Icd.DoesNotExist,
        IcdRevisionNotFoundError,
        IcdParameterNotFoundError,
    }
)


def _client_message(exc: Exception, context: str) -> str | None:
    """Return *exc*'s message if it is safe to surface, else ``None``.

    ``None`` makes ``build_error_response`` fall back to the canonical,
    localised message for the error code, so the HTTP status and error code of
    the response are unchanged — only the free-text detail is withheld.

    Must be called from inside an ``except`` block: on the masking path
    ``logger.exception`` reads the active exception from ``sys.exc_info()``.
    """
    if type(exc) in _CLIENT_SAFE_EXCEPTIONS:
        return str(exc) or None
    logger.exception(
        "Masked non-allow-listed %s in ICD endpoint '%s'",
        type(exc).__name__,
        context,
    )
    return None


def _icd_status(icd: Icd, status_map: dict[str, str] | None = None) -> str:
    """Resolve the wire-level ``status`` of *icd* from the workflow engine.

    Epic #934 WS1: ``status`` is a visible system attribute on the bootstrapped
    Icd definition, but the REST read projection (``_icd_to_dict``/``retrieve``)
    omitted it. Mirrors :func:`rest_api.mixins.workflow_state.WorkflowStateSerializerMixin.get_status`
    and :func:`mcp_server.tools.base.resolve_engine_status`: the workflow engine
    is the single source of truth, and ``Icd``'s fixed ``icd_default`` preset
    initial state is the fallback for a row the engine does not track.

    Pass a pre-batched *status_map* (:func:`_icd_status_map`) for list-shaped
    responses so a page of N ICDs costs a constant number of queries instead of
    N (the same batching rule the REST status mixin follows).
    """
    from persistence.tenancy import TenantContextNotSetError
    from workflow import state_reader

    if status_map is not None:
        state = status_map.get(str(icd.id))
    else:
        try:
            state = state_reader.current_state("Icd", icd.id)
        except TenantContextNotSetError:
            state = None
    return state or state_reader.initial_state("Icd")


def _icd_status_map(icds: list[Icd]) -> dict[str, str]:
    """Batch-resolve the wire ``status`` of every ICD in *icds* (one query set).

    Thin wrapper over ``workflow.state_reader.current_states``: like
    ``rest_api.mixins.workflow_state``, a list endpoint must not degrade into
    one engine lookup per row. An empty page or a missing ``TenantContext``
    resolves to no entries, so every ICD falls back to its preset initial
    state via :func:`_icd_status`.
    """
    if not icds:
        return {}
    from persistence.tenancy import TenantContextNotSetError
    from workflow import state_reader

    try:
        return state_reader.current_states("Icd", [icd.id for icd in icds])
    except TenantContextNotSetError:
        return {}


@extend_schema_view(
    # ``transitions`` serves GET and POST from one action; each method needs its
    # own response shape, so it gets one scoped decorator per verb.
    transitions=(
        extend_schema(
            methods=["GET"],
            summary="Read the ICD's workflow state and allowed transitions",
            responses={
                200: WorkflowTransitionsResponseSerializer,
                403: OpenApiResponse(description="No access to the ICD."),
                404: OpenApiResponse(description="ICD not found."),
            },
        ),
        extend_schema(
            methods=["POST"],
            summary="Perform a gated ICD workflow transition",
            request=WorkflowTransitionRequestSerializer,
            responses={
                200: transition_response_serializer(
                    "IcdTransitionResponseSerializer"
                ),
                400: OpenApiResponse(
                    description="target_state missing or malformed revision assertion."
                ),
                403: OpenApiResponse(description="Transition not permitted."),
                404: OpenApiResponse(description="ICD not found."),
                409: OpenApiResponse(description="Stale workflow revision (expected_version)."),
            },
        ),
    ),
    reactivate=extend_schema(
        summary="Reactivate a soft-deleted ICD",
        request=None,
        responses={
            200: write_response_serializer(
                "IcdReactivateResponseSerializer", IcdDetailSerializer
            ),
            400: OpenApiResponse(description="ICD is not currently outdated."),
            403: OpenApiResponse(description="Write role required."),
            404: OpenApiResponse(description="ICD not found."),
        },
    ),
    workflow_history=extend_schema(
        summary="Read the ICD's workflow audit trail",
        responses={
            200: WorkflowHistoryEntrySerializer(many=True),
            403: OpenApiResponse(description="No access to the ICD."),
            404: OpenApiResponse(description="ICD not found."),
        },
    ),
)
class IcdViewSet(WorkflowTransitionsMixin, BaseEntityViewSet):
    """REST ViewSet for ICD CRUD operations.

    REQ-173: transitions/ and workflow-history/ via WorkflowTransitionsMixin
    so ICDs share the same lifecycle machinery as every other artifact type.

    SA-20: no dedicated DRF serializer exists for ICD's DTO-built fields
    (create()/partial_update() hand-build IcdCreateDTO/IcdUpdateDTO), so
    ``serializer_class`` stays unset and the narrative fields are named via
    ``free_text_extra_fields`` instead — the same seam FreeTextSanitizationMixin
    uses for serializer-declared free text. No preset feature key for ICD
    endpoints exists yet in presets.registry.FEATURE_KEYS, so
    preset_endpoint_key stays "" (gate always passes), matching every other
    non-Baseline BaseEntityViewSet.

    Epic #934 / WS1 #935: writes validate through the shared
    ``ArtifactAttributeGateway.validate`` (via
    ``WorkflowTransitionsMixin._validate_attribute_definition``), the same
    single entry point every MCP write uses. Reads and the service-managed
    persistence stay direct — see the gateway module docstring.
    """

    pagination_class = StandardPagination
    workflow_item_type = "Icd"
    # REQ-L2-AS-037 / Epic #934 WS1: Icd is one of the eleven bootstrapped
    # artifact types, so its write paths validate the resolved
    # AttributeDefinition like every other type. Default preset ("") is used by
    # the workspace resolver.
    attribute_item_type = "Icd"
    free_text_extra_fields = (
        "name",
        "semantic_description",
        "preconditions",
        "postconditions",
        "invariants",
    )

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

    @staticmethod
    def _icd_custom_fields(icd: Icd) -> dict[str, Any]:
        """Return the extended attributes stored on *icd*'s backing Artifact.

        REQ-L2-AS-037 / Epic #934 WS1: the map lives on ``Artifact``; missing or
        unbacked rows normalize to an empty dict so the read contract is stable.
        """
        artifact = getattr(icd, "artifact", None)
        if artifact is None:
            return {}
        return getattr(artifact, "custom_fields", None) or {}

    def _icd_to_dict(
        self, icd: Icd, *, status_map: dict[str, str] | None = None
    ) -> dict[str, Any]:
        return {
            "id": str(icd.id),
            "name": icd.name,
            "workspace_id": str(icd.workspace_id),
            "source_element_id": str(icd.source_element_id),
            "target_element_id": str(icd.target_element_id),
            # #1075: the backing ``pl_artifact`` id, i.e. the id a TraceLink
            # endpoint is addressed by. Without it a client has no way to obtain
            # the correct UUID (``icd.id`` is a different id space) — the same
            # contract Requirement/ArchitectureElement already publish.
            "artifact_id": str(icd.artifact_id) if icd.artifact_id else None,
            # Epic #934 WS1: the visible ``status`` system attribute.
            "status": _icd_status(icd, status_map),
            "custom_fields": self._icd_custom_fields(icd),
            # Task 28c-2: was the current IcdVersion's UUID; that row no longer
            # exists, so this is the revision number instead.
            "current_revision": icd.current_revision,
            # Attribut v3 WS2 (#936): Artifact-level system fields, actor form.
            **artifact_system_fields(icd),
            "created_at": icd.created_at.isoformat() if icd.created_at else None,
        }

    def _icd_detail_to_dict(self, icd: Icd) -> dict[str, Any]:
        """Build the ``retrieve`` (REQ-L2-ICD-001) response body of *icd*.

        The detail projection is wider than the list projection
        (:meth:`_icd_to_dict`): it carries the narrative contract fields a list
        page omits. Both must agree on the fields they share — hence the same
        ``artifact_id`` (#1075) and workflow-engine ``status`` sourcing.
        """
        return {
            "id": str(icd.id),
            "name": icd.name,
            "workspace_id": str(icd.workspace_id),
            "source_element_id": str(icd.source_element_id),
            "target_element_id": str(icd.target_element_id),
            # #1075: see ``_icd_to_dict``. List and detail must agree.
            "artifact_id": str(icd.artifact_id) if icd.artifact_id else None,
            "version": icd.current_revision or 1,
            "direction": icd.direction,
            "interface_type": icd.interface_type,
            "semantic_description": icd.semantic_description,
            "preconditions": icd.preconditions or [],
            "postconditions": icd.postconditions or [],
            "invariants": icd.invariants or [],
            # Epic #934 WS1: the visible ``status`` system attribute.
            "status": _icd_status(icd),
            # REQ-L2-AS-037 / Epic #934 WS1: extended attributes.
            "custom_fields": self._icd_custom_fields(icd),
            # Attribut v3 WS2 (#936): Artifact-level system fields.
            **artifact_system_fields(icd),
            "created_at": icd.created_at.isoformat() if icd.created_at else None,
        }

    def _parameter_to_dict(self, param: IcdParameter) -> dict[str, Any]:
        """Convert IcdParameter ORM object to serializer-compatible dict."""
        return {
            "id": str(param.id),
            "icd_id": str(param.icd_id),
            "name": param.name,
            "description": param.description,
            "unit": param.unit,
            "data_type": param.data_type,
            "direction": param.direction,
            "min_value": param.min_value,
            "max_value": param.max_value,
            "nominal_value": param.nominal_value,
            "tolerance": param.tolerance,
            "ordering": param.ordering,
            "created_at": param.created_at.isoformat() if param.created_at else None,
            "updated_at": param.modified_at.isoformat() if param.modified_at else None,
        }

    @staticmethod
    def _snapshot_parameter_to_dict(
        icd: Icd, entry: dict[str, Any]
    ) -> dict[str, Any]:
        """Render one historical ``parameters_snapshot`` entry like a live row.

        ``id``/``created_at``/``updated_at`` are ``None``: a snapshot entry is
        a recorded value, not a row that can still be addressed or edited.
        """
        return {
            "id": None,
            "icd_id": str(icd.id),
            "name": entry.get("name", ""),
            "description": entry.get("description", ""),
            "unit": entry.get("unit", ""),
            "data_type": entry.get("data_type", ""),
            "direction": entry.get("direction", ""),
            "min_value": entry.get("min_value"),
            "max_value": entry.get("max_value"),
            "nominal_value": entry.get("nominal_value", ""),
            "tolerance": entry.get("tolerance", ""),
            "ordering": entry.get("ordering", 0),
            "created_at": None,
            "updated_at": None,
        }

    def _resolve_revision(
        self, icd: Icd, version_param: str | None
    ) -> IcdRevision:
        """Resolve a version_number query/body param to a contract revision.

        Defaults to the ICD's current revision when *version_param* is None or
        empty.

        Raises:
            IcdRevisionNotFoundError: No such revision for this ICD.
            ValueError: *version_param* is not an integer (mapped to 400 by
                the callers' existing ValueError handling).
        """
        if version_param is None or version_param == "":
            if not icd.current_revision:
                raise IcdRevisionNotFoundError(
                    f"ICD {icd.id} has no recorded revision"
                )
            return IcdRevision.from_icd(icd)

        target_number = int(version_param)
        if target_number == icd.current_revision:
            return IcdRevision.from_icd(icd)

        version_list = get_icd_history(icd_id=icd.id, tenant_id=icd.tenant_id)
        match = next(
            (v for v in version_list if v.version_number == target_number), None
        )
        if match is None:
            raise IcdRevisionNotFoundError(
                f"Revision {target_number} not found for ICD {icd.id}"
            )
        return match

    @staticmethod
    def _resolve_diff_range(request: Request, icd: Icd) -> tuple[int, int]:
        """Parse ``?from_version``/``?to_version`` into the compared revisions.

        REQ-L1-090 / REQ-L1-091: ``to_version`` defaults to the ICD's current
        revision, ``from_version`` to 0 (the creation baseline). A non-integer
        value is deliberately *not* handled here — it stays a ``ValueError``
        that the caller's handler maps, exactly as before.
        """
        from_version = int(request.query_params.get("from_version", "0"))
        current_ver = icd.current_revision or 1
        to_version = int(request.query_params.get("to_version", str(current_ver)))
        return from_version, to_version

    def _parameter_page(
        self, icd: Icd, revision: IcdRevision, *, tenant_id: Any
    ) -> list[dict[str, Any]]:
        """Serialize the parameters *revision* records for *icd*.

        REQ-L2-ICD-002: the current revision is the live row set, an older one
        its recorded ``parameters_snapshot`` (see the module docstring for the
        full ``?version=`` contract). A revision whose parameter set was never
        captured has no answer at all — it raises rather than render a
        confident empty list.
        """
        if revision.version_number == icd.current_revision:
            return [
                self._parameter_to_dict(item)
                for item in list_icd_parameters(icd_id=icd.id, tenant_id=tenant_id)
            ]
        if not revision.parameters_captured:
            raise IcdRevisionNotFoundError(
                f"Revision {revision.version_number} of ICD {icd.id} "
                "predates parameter snapshots; its parameter set was "
                "not recorded."
            )
        return [
            self._snapshot_parameter_to_dict(icd, entry)
            for entry in revision.parameters_snapshot
        ]

    @staticmethod
    def _parameter_create_dto(
        icd: Icd, data: dict[str, Any]
    ) -> IcdParameterCreateDTO:
        """Map validated serializer *data* onto an *icd* create payload."""
        return IcdParameterCreateDTO(
            icd_id=icd.id,
            name=data["name"],
            unit=data.get("unit", ""),
            data_type=data.get("data_type", "other"),
            direction=data.get("direction", "input"),
            description=data.get("description", ""),
            min_value=data.get("min_value"),
            max_value=data.get("max_value"),
            nominal_value=data.get("nominal_value", ""),
            tolerance=data.get("tolerance", ""),
            ordering=data.get("ordering", 0),
        )

    @staticmethod
    def _reject_stale_parameter_version(
        icd: Icd, requested_version: Any, lang: str
    ) -> Response | None:
        """Refuse a parameter write aimed at anything but the live contract.

        REQ-L2-ICD-002: a parameter can only be attached to the current
        revision; writing to a historical revision would have to mutate a
        recorded snapshot. ``int()`` stays inside the guard, not around it: a
        non-numeric ``version`` is a client error, not a 500.

        Returns:
            The 400 response to return, or ``None`` when the write is allowed.
        """
        if requested_version in (None, ""):
            return None
        try:
            targets_current = int(requested_version) == icd.current_revision
        except (TypeError, ValueError):
            targets_current = False
        if targets_current:
            return None
        return Response(
            build_error_response(
                "VALIDATION_ERROR",
                lang,
                message=(
                    "Parameters can only be added to the current "
                    f"revision ({icd.current_revision})."
                ),
            ),
            status=status.HTTP_400_BAD_REQUEST,
        )

    # -- workflow (REQ-173) --------------------------------------------------

    def _resolve_workflow_target(self, pk: str, ctx: Any) -> tuple[UUID, UUID]:
        """Resolve the Icd identified by *pk* to (item_id, workspace_id).

        Icd stores workspace_id directly (see _icd_to_dict), unlike
        ArchitectureElement which is scoped via its artifact.
        """
        try:
            icd = get_icd(UUID(pk), ctx.tenant_id)
        except Icd.DoesNotExist as exc:
            raise NotFoundError(str(exc)) from exc
        return icd.id, icd.workspace_id

    # -- list --------------------------------------------------------------

    @extend_schema(
        operation_id="icds_list",
        description="List ICDs, filtered by ``workspace_id``. Explicit list id (#1388).",
        parameters=[
            OpenApiParameter(
                "workspace_id",
                type=str,
                location=OpenApiParameter.QUERY,
                description="Restrict the list to one workspace.",
            ),
            OpenApiParameter(
                "include_outdated",
                type=bool,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Canonical spelling: include soft-deleted ICDs (their "
                    "workflow state is 'outdated'). Defaults to false."
                ),
            ),
            OpenApiParameter(
                "include_deleted",
                type=bool,
                location=OpenApiParameter.QUERY,
                required=False,
                deprecated=True,
                description=(
                    "Deprecated alias of `include_outdated`: supported through "
                    "1.11.0 (inclusive); removal no earlier than 1.12.0 "
                    "(P2.1 / m-8). When both are sent, `include_outdated` wins."
                ),
            ),
        ],
        responses={
            200: IcdListResponseSerializer,
            400: OpenApiResponse(description="workspace_id is not a valid UUID."),
            401: OpenApiResponse(description="No valid credential."),
        },
    )
    def list(self, request: Request, **kwargs: Any) -> Response:
        """GET /api/v1/icds/ — list ICDs, filtered by workspace_id."""
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            workspace_id, error = parse_workspace_id(
                request.query_params.get("workspace_id"),
                lang,
            )
            if error is not None:
                return error
            icds = list_icds(
                workspace_id=workspace_id,
                tenant_id=ctx.tenant_id,
                include_deleted=parse_include_deleted(request.query_params),
            )
            status_map = _icd_status_map(icds)
            serialized = [
                self._icd_to_dict(icd, status_map=status_map) for icd in icds
            ]
            return self._paginate(request, serialized)
        except Exception:  # noqa: BLE001 — module-wide boundary; _internal_error logs
            return _internal_error(lang, "list")

    # -- create ------------------------------------------------------------

    @extend_schema(
        summary="Create an ICD with its initial contract revision",
        request=IcdCreateRequestSerializer,
        responses={
            201: write_response_serializer(
                "IcdCreateWriteResponseSerializer", IcdCreateResponseSerializer
            ),
            400: OpenApiResponse(
                description="Missing required fields, unknown field, or contract validation failure."
            ),
        },
    )
    def create(self, request: Request, **kwargs: Any) -> Response:
        """POST /api/v1/icds/ — create a new ICD with initial version."""
        lang = detect_lang(request)
        try:
            # #851: no serializer on this path, so carry the guard here.
            invalid = reject_unknown_fields(request.data, _ICD_CREATE_FIELDS, lang)
            if invalid is not None:
                return invalid

            ctx = get_auth_context(request)
            tenant = self._resolve_tenant(request)
            user = self._resolve_user(request)

            name = request.data.get("name")
            workspace_id = request.data.get("workspace_id")
            source_element_id = request.data.get("source_element_id")
            target_element_id = request.data.get("target_element_id")

            if not name or not workspace_id or not source_element_id or not target_element_id:
                return Response(
                    build_error_response(
                        "VALIDATION_ERROR", lang,
                        message="name, workspace_id, source_element_id, target_element_id are required",
                    ),
                    status=status.HTTP_400_BAD_REQUEST,
                )
            # #2487: "   " is truthy before the strip and would otherwise become
            # a nameless row; reject it before calling the service.
            clean_name = str(name).strip()
            if not clean_name:
                return Response(
                    build_error_response(
                        "VALIDATION_ERROR", lang,
                        message="name must not be blank",
                    ),
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # REQ-L2-AS-037 / Epic #934 WS1: run the resolved definition guard
            # whenever the payload carries extended attributes, so an
            # out-of-rule value is rejected with 400 instead of being persisted
            # unvalidated (Icd previously had no attribute binding at all). The
            # gate keeps writes without attributes on the pre-existing path —
            # this ViewSet's unit tests run without a bootstrapped definition.
            custom_fields = request.data.get("custom_fields")
            if "custom_fields" in request.data:
                definition_error = self._validate_attribute_definition(
                    ctx,
                    UUID(str(workspace_id)),
                    dict(request.data) if isinstance(request.data, dict) else {},
                    None,
                )
                if definition_error is not None:
                    return definition_error

            dto = IcdCreateDTO(
                tenant_id=tenant.id,
                workspace_id=UUID(str(workspace_id)),
                name=clean_name,
                source_element_id=UUID(str(source_element_id)),
                target_element_id=UUID(str(target_element_id)),
                direction=request.data.get("direction", IcdDirection.UNIDIRECTIONAL),
                interface_type=request.data.get("interface_type", ""),
                semantic_description=request.data.get("semantic_description", ""),
                preconditions=request.data.get("preconditions", []),
                postconditions=request.data.get("postconditions", []),
                invariants=request.data.get("invariants", []),
                created_by_id=str(user.id) if user else None,
                custom_fields=custom_fields,
                ctx=ctx,
            )
            with rule_write(sent=sent_names(request.data)):
                result = create_icd(dto)
                # Attribut v3 WS2 (#936): owner/reporter/priority live on Artifact.
                self._apply_artifact_system_fields(request, "Icd", result.icd, ctx)
            return Response(
                {
                    "id": str(result.icd.id),
                    "name": result.icd.name,
                    "workspace_id": str(result.icd.workspace_id),
                    "source_element_id": str(result.icd.source_element_id),
                    "target_element_id": str(result.icd.target_element_id),
                    "version": result.icd.current_revision or 1,
                    # Epic #934 WS1: ``status`` is a visible system attribute;
                    # list/retrieve and every MCP icd.* response already carry
                    # it, so create must too (parity -- resolve it exactly like
                    # retrieve does).
                    "status": _icd_status(result.icd),
                    # REQ-L2-AS-037 / Epic #934 WS1: echo the persisted map.
                    "custom_fields": self._icd_custom_fields(result.icd),
                    # Attribut v3 WS2 (#936): Artifact-level system fields.
                    **artifact_system_fields(result.icd),
                    "created_at": result.icd.created_at.isoformat() if result.icd.created_at else None,
                },
                status=status.HTTP_201_CREATED,
            )
        except IcdConflictError as exc:
            # #1661: a second ICD for the same source/target pair is a
            # caller-visible conflict, not a server fault.
            return Response(
                build_error_response("CONFLICT", lang, message=str(exc)),
                status=status.HTTP_409_CONFLICT,
            )
        except ValidationError as exc:
            return _service_error_response(exc, lang)
        except ValueError as exc:
            # #104: create_icd() raises ValueError on ContractValidator syntax
            # failures (missing fields, wrong types, oversized free-text —
            # SEMANTIC_DESCRIPTION_MAX_LENGTH). This is a client input error,
            # not a server fault, so map it to 400 instead of falling through
            # to the generic 500 handler below.
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    message=_client_message(exc, "create"),
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception:  # noqa: BLE001 — module-wide boundary; _internal_error logs
            return _internal_error(lang, "create")

    # -- retrieve ----------------------------------------------------------

    @extend_schema(
        summary="Read one ICD's contract header and narrative fields",
        responses={
            200: IcdDetailSerializer,
            404: OpenApiResponse(description="ICD not found."),
        },
    )
    def retrieve(self, request: Request, pk: str, **kwargs: Any) -> Response:
        """GET /api/v1/icds/<pk>/ — retrieve ICD details with current version info."""
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            icd = get_icd(UUID(pk), ctx.tenant_id)
            # Task 28c-2: the current contract is the header. This used to
            # walk the whole IcdVersion history just to read its last row.
            return Response(self._icd_detail_to_dict(icd))
        except Icd.DoesNotExist:
            return Response(
                build_error_response("NOT_FOUND", lang),
                status=status.HTTP_404_NOT_FOUND,
            )
        except Exception:  # noqa: BLE001 — module-wide boundary; _internal_error logs
            return _internal_error(lang, "retrieve")

    # -- partial_update ----------------------------------------------------

    @extend_schema(
        summary="Append a new ICD contract revision",
        request=IcdUpdateRequestSerializer,
        responses={
            200: write_response_serializer(
                "IcdUpdateWriteResponseSerializer", IcdUpdateResponseSerializer
            ),
            400: OpenApiResponse(
                description="Unknown field or contract validation failure."
            ),
            404: OpenApiResponse(description="ICD not found."),
        },
    )
    def partial_update(self, request: Request, pk: str, **kwargs: Any) -> Response:
        """PATCH /api/v1/icds/<pk>/ — update ICD (creates new version)."""
        lang = detect_lang(request)
        try:
            # #851: no serializer on this path, so carry the guard here.
            invalid = reject_unknown_fields(request.data, _ICD_UPDATE_FIELDS, lang)
            if invalid is not None:
                return invalid

            ctx = get_auth_context(request)
            user = self._resolve_user(request)

            # REQ-L2-AS-037 / Epic #934 WS1: same definition guard as create,
            # gated on the payload actually carrying extended attributes.
            if "custom_fields" in request.data:
                existing_icd = get_icd(UUID(pk), ctx.tenant_id)
                definition_error = self._validate_attribute_definition(
                    ctx,
                    existing_icd.workspace_id,
                    dict(request.data) if isinstance(request.data, dict) else {},
                    {"__exists__": True},
                )
                if definition_error is not None:
                    return definition_error

            dto = IcdUpdateDTO(
                name=request.data.get("name"),
                direction=request.data.get("direction"),
                interface_type=request.data.get("interface_type"),
                semantic_description=request.data.get("semantic_description"),
                preconditions=request.data.get("preconditions"),
                postconditions=request.data.get("postconditions"),
                invariants=request.data.get("invariants"),
                modified_by_id=str(user.id) if user else None,
                custom_fields=request.data.get("custom_fields"),
                ctx=ctx,
            )
            with rule_write(sent=sent_names(request.data)):
                result = update_icd(icd_id=UUID(pk), payload=dto, tenant_id=ctx.tenant_id)
                # Attribut v3 WS2 (#936): owner/reporter/priority live on Artifact.
                self._apply_artifact_system_fields(request, "Icd", result.icd, ctx)
            return Response({
                "id": str(result.icd.id),
                "name": result.icd.name,
                "version": result.icd.current_revision or 1,
                "direction": result.current_version.direction if result.current_version else None,
                # Epic #934 WS1: keep ``status`` on the update response too --
                # list/retrieve and every MCP icd.* response carry it, so a
                # write round-trip must not drop it.
                "status": _icd_status(result.icd),
                # REQ-L2-AS-037 / Epic #934 WS1: echo the persisted map.
                "custom_fields": self._icd_custom_fields(result.icd),
                # Attribut v3 WS2 (#936): Artifact-level system fields.
                **artifact_system_fields(result.icd),
            })
        except Icd.DoesNotExist:
            return Response(
                build_error_response("NOT_FOUND", lang),
                status=status.HTTP_404_NOT_FOUND,
            )
        except ValidationError as exc:
            return _service_error_response(exc, lang)
        except ValueError as exc:
            # #104: see create() — syntax/size validation errors are client
            # errors (400), not server faults.
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    message=_client_message(exc, "partial_update"),
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception:  # noqa: BLE001 — module-wide boundary; _internal_error logs
            return _internal_error(lang, "partial_update")

    # -- destroy -----------------------------------------------------------

    @extend_schema(
        summary="Delete an ICD (soft-delete)",
        responses={
            204: OpenApiResponse(response=None, description="Deleted; no body."),
            404: OpenApiResponse(description="ICD not found."),
        },
    )
    def destroy(self, request: Request, pk: str, **kwargs: Any) -> Response:
        """DELETE /api/v1/icds/<pk>/ — soft-delete an ICD (#1381).

        Returns 204, but the row is not removed: a subsequent GET answers 200
        with ``status="outdated"``, matching every other artifact type. Restore
        with ``POST /api/v1/icds/<pk>/reactivate/``.
        """
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            delete_icd(
                UUID(pk),
                ctx.tenant_id,
                ctx=ctx,
                change_reason=parse_change_reason(request),
            )
            return Response(status=status.HTTP_204_NO_CONTENT)
        except Icd.DoesNotExist:
            return Response(
                build_error_response("NOT_FOUND", lang),
                status=status.HTTP_404_NOT_FOUND,
            )
        except (ValidationError, NotFoundError, PermissionDeniedError) as exc:
            # A reaction-rule block (RULE_BLOCKED) is a domain refusal, not an
            # internal error; map it through the shared envelope.
            from rest_api.views import _service_error_response

            return _service_error_response(exc, lang)
        except Exception:  # noqa: BLE001 — module-wide boundary; _internal_error logs
            return _internal_error(lang, "destroy")

    # -- reactivate --------------------------------------------------------

    @extend_schema(
        summary="Restore a soft-deleted ICD",
        responses={
            200: write_response_serializer(
                "IcdReactivateResponseSerializer", IcdDetailSerializer
            ),
            404: OpenApiResponse(description="ICD not found."),
        },
    )
    @action(detail=True, methods=["post"], url_path="reactivate")
    def reactivate(self, request: Request, pk: str, **kwargs: Any) -> Response:
        """POST /api/v1/icds/<pk>/reactivate/ — undo the soft-delete (#1381)."""
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            icd = reactivate_icd(UUID(pk), ctx.tenant_id, ctx=ctx)
            return Response(self._icd_detail_to_dict(icd))
        except Icd.DoesNotExist:
            return Response(
                build_error_response("NOT_FOUND", lang),
                status=status.HTTP_404_NOT_FOUND,
            )
        except (ValidationError, NotFoundError, PermissionDeniedError) as exc:
            # A reaction-rule block (RULE_BLOCKED) is a domain refusal, not an
            # internal error; map it through the shared envelope.
            from rest_api.views import _service_error_response

            return _service_error_response(exc, lang)
        except Exception:  # noqa: BLE001 — module-wide boundary; _internal_error logs
            return _internal_error(lang, "reactivate")

    # -- versions ----------------------------------------------------------

    @extend_schema(
        summary="List the ICD's contract revisions (oldest first)",
        responses={
            200: ArtifactVersionEntrySerializer(many=True),
            404: OpenApiResponse(description="ICD not found."),
        },
    )
    @action(detail=True, methods=["get"], url_path="versions")
    def versions(self, request: Request, pk: str, **kwargs: Any) -> Response:
        """GET /api/v1/icds/<pk>/versions/ — list available versions.

        Datenmodell-Konsolidierung Task 29 (Milestone M5): routes through the
        generic ``ArtifactDiffService.list_versions`` — the same entry point
        every other artifact type uses — rather than hand-rolling the entry
        shape from :func:`icd.services.get_icd_history`. An ICD's
        ``workspace_id`` is a required (non-nullable) column, so every ICD has
        a backing Artifact and therefore a real revision list.
        """
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            icd = get_icd(UUID(pk), ctx.tenant_id)
            if icd.artifact_id is None:
                return Response([creation_baseline_entry()])
            result = ArtifactDiffService().list_versions(icd.artifact_id, ctx)
            return Response(result)
        except Icd.DoesNotExist:
            return Response(
                build_error_response("NOT_FOUND", lang),
                status=status.HTTP_404_NOT_FOUND,
            )
        except Exception:  # noqa: BLE001 — module-wide boundary; _internal_error logs
            return _internal_error(lang, "versions")

    # -- diff --------------------------------------------------------------

    @extend_schema(
        summary="Field-level diff between two ICD contract revisions",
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
            404: OpenApiResponse(description="ICD or requested version not found."),
        },
    )
    @action(detail=True, methods=["get"], url_path="diff")
    def diff(self, request: Request, pk: str, **kwargs: Any) -> Response:
        """GET /api/v1/icds/<pk>/diff/?from_version=1&to_version=2

        REQ-L1-090 / REQ-L1-091: Structured field-level diff for ICDs.

        Datenmodell-Konsolidierung Task 29 (Milestone M5): routes through the
        generic ``ArtifactDiffService.diff`` instead of hand-rolling the
        Design-by-Contract field comparison. This closes a latent gap in the
        hand-rolled version: it compared only six of the eight fields
        registered in ``_ENTITY_FIELDS["Icd"]`` (``name`` and
        ``parameters_snapshot`` were never diffed), so a name or parameter
        change never showed up in a diff.
        """
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            icd = get_icd(UUID(pk), ctx.tenant_id)

            from_version, to_version = self._resolve_diff_range(request, icd)

            if icd.artifact_id is None:
                return Response(
                    build_error_response(
                        "NOT_FOUND", lang, message=f"Version {to_version} not found"
                    ),
                    status=status.HTTP_404_NOT_FOUND,
                )

            result = ArtifactDiffService().diff(
                artifact_id=icd.artifact_id,
                from_version=from_version,
                to_version=to_version,
                ctx=ctx,
            )
            return Response(result)
        except Icd.DoesNotExist:
            return Response(
                build_error_response("NOT_FOUND", lang),
                status=status.HTTP_404_NOT_FOUND,
            )
        except NotFoundError as exc:
            return Response(
                build_error_response("NOT_FOUND", lang, message=_client_message(exc, "diff")),
                status=status.HTTP_404_NOT_FOUND,
            )
        except Exception:  # noqa: BLE001 — module-wide boundary; _internal_error logs
            return _internal_error(lang, "diff")

    # -- similar -----------------------------------------------------------

    @extend_schema(
        summary="Find ICDs semantically similar to this one",
        parameters=[
            OpenApiParameter(
                "limit", type=int, location=OpenApiParameter.QUERY, default=10
            ),
        ],
        responses={
            200: IcdSimilarHitSerializer(many=True),
            400: OpenApiResponse(description="The ICD has no embedding / invalid input."),
            404: OpenApiResponse(description="ICD not found."),
            503: OpenApiResponse(description="The vector store is unavailable."),
        },
    )
    @action(detail=True, methods=["get"], url_path="similar")
    def similar(self, request: Request, pk: str, **kwargs: Any) -> Response:
        """GET /api/v1/icds/<pk>/similar/?limit=10 — semantic similarity search.

        REQ-L2-VS-004: Returns the top-N ICDs most similar to <pk> by cosine
        distance over the Icd row's pgvector embedding. Returns 400 when the
        ICD has no embedding, 503 when pgvector is unavailable.

        T-A2-8: the query is scoped to the ICD's own workspace, read off the
        tenant-scoped row — not off a request parameter. Without a scope the
        optional Qdrant backend could not be addressed at all (it needs one
        collection per workspace), so the service degrades to pgvector instead
        of failing the request.
        """
        lang = detect_lang(request)
        try:
            limit = int(request.query_params.get("limit", "10"))
        except (ValueError, TypeError):
            limit = 10

        try:
            ctx = get_auth_context(request)
            # T-A2-8: the row is the authority for the workspace scope; its
            # absence is already a 404 (the service re-raises DoesNotExist).
            icd = get_icd(UUID(pk), ctx.tenant_id)
            results = find_similar_icds(
                icd_id=UUID(pk),
                tenant_id=ctx.tenant_id,
                limit=limit,
                workspace_id=icd.workspace_id,
                ctx=ctx,
            )
        except Icd.DoesNotExist:
            return Response(
                build_error_response("NOT_FOUND", lang),
                status=status.HTTP_404_NOT_FOUND,
            )
        except ValueError as exc:
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    message=_client_message(exc, "similar"),
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except IcdPgVectorUnavailableError as exc:
            return Response(
                build_error_response(
                    "SERVICE_UNAVAILABLE",
                    lang,
                    message=_client_message(exc, "similar"),
                ),
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except Exception:  # noqa: BLE001 — module-wide boundary; _internal_error logs
            return _internal_error(lang, "similar")

        return Response(
            [
                {
                    "icd_id": str(hit.icd_id),
                    "name": hit.name,
                    "interface_type": hit.interface_type,
                    "version_number": hit.version_number,
                    "similarity_score": hit.similarity_score,
                }
                for hit in results
            ]
        )

    # -- parameters (REQ-L2-ICD-002) ---------------------------------------

    @extend_schema(
        methods=["GET"],
        summary="List the resolved revision's interface parameters",
        parameters=[
            OpenApiParameter(
                "version",
                type=int,
                location=OpenApiParameter.QUERY,
                description=(
                    "Contract revision to read; defaults to the current one. An "
                    "older revision is served read-only from its recorded "
                    "snapshot."
                ),
            ),
        ],
        responses={
            200: IcdParameterListResponseSerializer,
            400: OpenApiResponse(description="version is not an integer."),
            404: OpenApiResponse(
                description="ICD, revision or recorded parameter snapshot not found."
            ),
        },
    )
    @extend_schema(
        methods=["POST"],
        summary="Add one interface parameter to the live contract revision",
        request=IcdParameterSerializer,
        responses={
            201: IcdParameterSerializer,
            400: OpenApiResponse(
                description="Invalid body, or `version` targets a historical revision."
            ),
            404: OpenApiResponse(description="ICD not found."),
        },
    )
    @action(detail=True, methods=["get", "post"], url_path="parameters")
    def parameters(self, request: Request, pk: str, **kwargs: Any) -> Response:
        """GET/POST /api/v1/icds/<pk>/parameters/?version=<n>

        GET  — list structured parameters (default: the current revision; an
               older revision is served from its recorded snapshot — see the
               module docstring for the full ``?version=`` contract).
        POST — create a structured parameter on the current revision.
        """
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            icd = get_icd(UUID(pk), ctx.tenant_id)
        except Icd.DoesNotExist:
            return Response(
                build_error_response("NOT_FOUND", lang),
                status=status.HTTP_404_NOT_FOUND,
            )
        except Exception:  # noqa: BLE001 — module-wide boundary; _internal_error logs
            return _internal_error(lang, "parameters")

        if request.method == "GET":
            return self._parameters_list(request, icd, ctx, lang)
        return self._parameters_create(request, icd, ctx, lang)

    def _parameters_list(
        self, request: Request, icd: Icd, ctx: Any, lang: str
    ) -> Response:
        """GET half of ``parameters``: list the resolved revision's parameters."""
        try:
            revision = self._resolve_revision(icd, request.query_params.get("version"))
            serialized = self._parameter_page(icd, revision, tenant_id=ctx.tenant_id)
        except IcdRevisionNotFoundError as exc:
            return Response(
                build_error_response(
                    "NOT_FOUND",
                    lang,
                    message=_client_message(exc, "parameters_list"),
                ),
                status=status.HTTP_404_NOT_FOUND,
            )
        except ValueError as exc:
            # Non-integer ?version= — echoes only the caller's own input.
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    message=_client_message(exc, "parameters_list"),
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception:  # noqa: BLE001 — module-wide boundary; _internal_error logs
            return _internal_error(lang, "parameters")
        return self._paginate(request, serialized)

    def _parameters_create(
        self, request: Request, icd: Icd, ctx: Any, lang: str
    ) -> Response:
        """POST half of ``parameters``: add one parameter to the live contract."""
        ser = IcdParameterSerializer(data=request.data)
        if not ser.is_valid():
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    details=[{"field": k, "errors": v} for k, v in ser.errors.items()],
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        data = ser.validated_data
        stale_version = self._reject_stale_parameter_version(
            icd, request.data.get("version"), lang
        )
        if stale_version is not None:
            return stale_version
        try:
            payload = self._parameter_create_dto(icd, data)
            item = create_icd_parameter(payload, tenant_id=ctx.tenant_id)
        except Icd.DoesNotExist as exc:
            return Response(
                build_error_response(
                    "NOT_FOUND",
                    lang,
                    message=_client_message(exc, "parameters_create"),
                ),
                status=status.HTTP_404_NOT_FOUND,
            )
        except ValueError as exc:
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    message=_client_message(exc, "parameters_create"),
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception:  # noqa: BLE001 — module-wide boundary; _internal_error logs
            return _internal_error(lang, "parameters")
        return Response(
            IcdParameterSerializer(self._parameter_to_dict(item)).data,
            status=status.HTTP_201_CREATED,
        )

    @extend_schema(
        methods=["PATCH"],
        summary="Update one interface parameter",
        request=IcdParameterSerializer,
        responses={
            200: IcdParameterSerializer,
            400: OpenApiResponse(description="Invalid body."),
            404: OpenApiResponse(description="Parameter not found."),
        },
    )
    @extend_schema(
        methods=["DELETE"],
        summary="Delete one interface parameter",
        responses={
            204: OpenApiResponse(response=None, description="Deleted; no body."),
            404: OpenApiResponse(description="Parameter not found."),
        },
    )
    @action(
        detail=True,
        methods=["patch", "delete"],
        url_path=r"parameters/(?P<parameter_id>[0-9a-fA-F-]{36})",
    )
    def parameter_detail(
        self, request: Request, pk: str, parameter_id: str, **kwargs: Any
    ) -> Response:
        """PATCH/DELETE /api/v1/icds/<pk>/parameters/<parameter_id>/

        PATCH  — update a structured parameter.
        DELETE — delete a structured parameter.
        """
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
        except Exception:  # noqa: BLE001 — module-wide boundary; _internal_error logs
            return _internal_error(lang, "parameter_detail")

        if request.method == "DELETE":
            try:
                delete_icd_parameter(UUID(parameter_id), tenant_id=ctx.tenant_id)
            except IcdParameterNotFoundError as exc:
                return Response(
                    build_error_response(
                        "NOT_FOUND",
                        lang,
                        message=_client_message(exc, "parameters_delete"),
                    ),
                    status=status.HTTP_404_NOT_FOUND,
                )
            except Exception:  # noqa: BLE001 — module-wide boundary; _internal_error logs
                return _internal_error(lang, "parameter_detail")
            return Response(status=status.HTTP_204_NO_CONTENT)

        # PATCH — update
        ser = IcdParameterSerializer(data=request.data, partial=True)
        if not ser.is_valid():
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    details=[{"field": k, "errors": v} for k, v in ser.errors.items()],
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        data = ser.validated_data
        try:
            payload = IcdParameterUpdateDTO(
                name=data.get("name"),
                unit=data.get("unit"),
                data_type=data.get("data_type"),
                direction=data.get("direction"),
                description=data.get("description"),
                min_value=data.get("min_value"),
                max_value=data.get("max_value"),
                nominal_value=data.get("nominal_value"),
                tolerance=data.get("tolerance"),
                ordering=data.get("ordering"),
            )
            item = update_icd_parameter(
                UUID(parameter_id), payload, tenant_id=ctx.tenant_id
            )
        except IcdParameterNotFoundError as exc:
            return Response(
                build_error_response(
                    "NOT_FOUND",
                    lang,
                    message=_client_message(exc, "parameters_update"),
                ),
                status=status.HTTP_404_NOT_FOUND,
            )
        except ValueError as exc:
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    message=_client_message(exc, "parameters_update"),
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception:  # noqa: BLE001 — module-wide boundary; _internal_error logs
            return _internal_error(lang, "parameter_detail")
        return Response(IcdParameterSerializer(self._parameter_to_dict(item)).data)
