"""WorkflowTransitionsMixin — shared workflow REST actions (REQ-165 / REQ-167).

Adds the two workflow endpoints that every workflow-backed entity ViewSet needs:

    GET  /api/v1/<entity>/{pk}/transitions/       → current state + allowed moves
    POST /api/v1/<entity>/{pk}/transitions/       → perform a gated transition
    POST /api/v1/<entity>/{pk}/reactivate/        → undo a soft-delete (GH-443)
    GET  /api/v1/<entity>/{pk}/workflow-history/   → append-only audit trail

The WorkflowEngine (via ``WorkflowFacade``) is the single authority for the
transition: role gates, change_reason and signature gates are enforced there and
their errors propagate unchanged to the HTTP layer. This mixin only translates
between HTTP and the facade — no business logic (REQ-L3-RA001-004).

Extracted from the original inline ``RequirementViewSet`` actions so all entity
types (Requirement, StakeholderNeed, Adr, Risk, Issue, ChangeRequest, TestCase)
share one implementation and one response contract.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from rest_framework import status
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response

from application.preset_policy_service import get_preset_policy_service
from application.services import (
    NotFoundError,
    PermissionDeniedError,
    WorkflowFacade,
)
from rest_api.auth_enforcer import get_auth_context
from rest_api.mixins.etag import IfMatchMismatch, InvalidIfMatch

#: Keys that are never writable through PATCH on any entity, whether or not the
#: serializer happens to declare them (#269, finding 5). ``workspace_id`` is a
#: create-time field — a PATCH carrying it is an attempted cross-workspace move,
#: which has to go through the dedicated move flow. ``is_admin`` is not a field
#: of any entity at all; it is listed explicitly so a mass-assignment probe gets
#: a precise error instead of the generic "unknown field".
_PROTECTED_PATCH_FIELDS = frozenset(
    {
        "artifact_id",
        "created_at",
        "created_by_id",
        "id",
        "is_admin",
        "modified_by_id",
        "tenant_id",
        "updated_at",
        "uid",
        "version",
        "workspace_id",
    }
)

#: Keys accepted on every entity even when the serializer does not declare them.
#: ``change_reason`` and ``custom_fields`` are sent by the UI detail panels on
#: every save, and ``expected_version`` carries optimistic-locking state, so
#: rejecting them as "unknown" would break working save paths.
#:
#: SYSTEMAUDIT_2026-08-29 (REST finding 1): ``expected_version`` is now declared
#: by ``ExpectedVersionSerializerMixin`` on every entity serializer *and*
#: honoured by the matching service, so this entry is no longer what makes the
#: key pass. It stays because this guard also runs for handlers validating
#: against a serializer that does not mix the field in, and because letting the
#: key through without enforcement — which is exactly what happened before the
#: audit — is worse than rejecting it: the client believes it is protected.
_ALWAYS_ALLOWED_PATCH_FIELDS = frozenset(
    {"change_reason", "custom_fields", "expected_version"}
)


def _same_status(candidate: Any, current: str) -> bool:
    """Compare a client-supplied status against the stored one, leniently.

    Status labels are mirrored across the WorkflowEngine and the entity's own
    column and still differ in casing between entity types (``'draft'`` for the
    persistence-app entities vs ``'Draft'`` for ``Adr``; TestCase joined the
    lowercase group in GH-453). Comparing case-insensitively keeps a harmless
    echo of the value the client just read via GET from being treated as a
    status *change*, which under #263 cost the user the rest of their edit.

    It also absorbs the GH-453 rename for clients that cached the old
    Title-Case TestCase status and echo it back on the next PATCH.
    """
    return str(candidate).strip().casefold() == str(current).strip().casefold()


def _latest_proposal_actor(
    item_id: UUID, item_type: str, workspace_id: UUID
) -> str | None:
    """Return the actor of the newest ``-> "proposed"`` history entry, or None.

    Split out from :func:`resolve_proposed_by` so the pure decision logic stays
    testable without a database.
    """
    from workflow.models import WorkflowHistoryEntry, WorkflowItemState

    state = WorkflowItemState.objects.filter(
        item_id=item_id, item_type=item_type, workspace_id=workspace_id
    ).first()
    if state is None:
        return None
    entry = (
        WorkflowHistoryEntry.objects.filter(item_state=state, to_state="proposed")
        .order_by("-transitioned_at")
        .first()
    )
    return entry.transitioned_by if entry is not None else None


def resolve_workflow_version(
    item_id: UUID | str,
    item_type: str,
    workspace_id: UUID | str,
) -> int | None:
    """Return the item's current ``WorkflowItemState.version``, or ``None``.

    M3: ``expected_version``/``If-Match`` on ``transitions/`` is only usable if
    the client can *read* the revision it is supposed to echo back. Neither the
    GET nor the POST response carried it, so a client had to reach into a second
    endpoint (or guess) to build the precondition — the guard was discoverable
    only from the source. ``None`` means "no workflow state row for this item",
    which is a legitimate answer for a definition-less workspace and must not be
    confused with revision 0.

    API-001 (comment corrected, query deliberately unchanged): the former
    rationale for this ``unscoped`` read claimed the thread-local tenant is
    not set at this point in a view. That is factually wrong — authentication
    activation arms BOTH the thread-local ``TenantContext`` and the
    row-level-security GUC before the view executes, so the scoped manager is
    safe here and would not raise ``TenantContextNotSetError`` on an authorized
    request. The ``unscoped`` query is kept as-is (changing it is out of scope
    for this fix); its previous justification is retracted, not asserted.
    ``item_id``/``workspace_id`` were in any case resolved by
    ``_resolve_workflow_target`` under the caller's authorization.
    """
    from workflow.models import WorkflowItemState

    return (
        WorkflowItemState.unscoped.filter(
            item_id=item_id, item_type=item_type, workspace_id=workspace_id
        )
        .values_list("version", flat=True)
        .first()
    )


def resolve_proposed_by(
    current_state: str | None,
    item_id: UUID,
    item_type: str,
    workspace_id: UUID,
) -> str | None:
    """Return the proposing agent's label when the item is a proposal.

    Spec §4.4: the artifact header shows "Vorschlag von {agent_label}" instead
    of the plain status badge. Returns ``None`` for every non-proposed item so
    the UI can branch on a single nullable field.
    """
    if current_state != "proposed":
        return None
    return _latest_proposal_actor(item_id, item_type, workspace_id)


@dataclass(frozen=True)
class _WorkflowRevision:
    """Minimal entity shape ``compute_etag`` reads: only ``.version``.

    GH-1396: on ``transitions/`` the ``If-Match`` tag denotes the
    ``WorkflowItemState`` revision, not the entity ETag. Wrapping that number in
    the shape ``compute_etag`` already understands lets the tag-list comparison
    stay in one place instead of growing a second ETag dialect.
    """

    version: int | None


def _coerce_expected_version(value: Any) -> int | None:
    """Normalise a client-asserted revision to an int, or ``None`` for "unset".

    Unlike the PATCH routes, this action reads ``request.data`` directly, so the
    asserted revision arrives as whatever the client sent — an ``If-Match`` tag
    is already an int, but the legacy body field is usually a JSON *string* or
    an int, and ``"3" != 3`` in Python would make every string-sending client
    fail the engine's compare forever.

    Raises:
        ValueError: The value is present but is not an integer.
    """
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(
            f"expected_version must be an integer, got {value!r}."
        ) from None


class WorkflowTransitionsMixin:
    """Adds GET/POST ``transitions/`` and GET ``workflow-history/`` actions.

    Subclasses must declare::

        workflow_item_type: str   # e.g. "Adr", "Risk", "Requirement", ...

    and implement::

        _resolve_workflow_target(self, pk, ctx) -> tuple[UUID, UUID]
            # returns (item_id, workspace_id); raises NotFoundError /
            # PermissionDeniedError on not-found or permission denied, and
            # ValueError on a malformed pk.

    Subclasses may override ``_serialize_after_transition`` to embed the refreshed
    entity in the transition POST response.

    All current users inherit ``BaseEntityViewSet``, which mixes in
    ``ETagMixin`` — the POST action relies on its ``resolve_expected_version``
    to turn a client-asserted ``If-Match`` header or ``expected_version`` body
    field into the engine's ``expected_version`` (CR-08).
    """

    workflow_item_type: str = ""

    #: Item type this ViewSet's rows are keyed by in the attribute definition
    #: (e.g. ``"Requirement"``). ``None`` disables definition-driven field
    #: validation for the ViewSet — used by the ViewSets that are not one of
    #: the eleven bootstrapped artifact types.
    attribute_item_type: str | None = None

    def resolve_expected_version_int(
        self, request: Request, data: Mapping[str, Any]
    ) -> int | None:
        """``resolve_expected_version`` + integer coercion.

        The generic ``transitions/`` POST already coerces the resolved value
        (``_coerce_expected_version``); the dedicated special-routes that go
        through a service wrapper (``/adrs/{pk}/supersede/``,
        ``/change-requests/{pk}/transition/``) need the same normalisation so
        a JSON string ``"3"`` and an int ``3`` both compare correctly against
        the engine's ``WorkflowItemState.version`` (AUD-2026-09-282).

        Raises:
            ValueError: The asserted revision is present but not an integer.
            InvalidIfMatch: The ``If-Match`` header is not a valid field-value
                (GH-1396); the view layer answers 400 ``INVALID_IF_MATCH``.
            IfMatchMismatch: No strong tag can match the workflow revision
                (GH-1396); the view layer answers 409 ``CONFLICT`` (CR-08).

        GH-1396 note: these routes cannot resolve the current workflow revision
        here (they do not all know the workspace yet), so a *tag list* is a
        mismatch rather than an "any tag matches" comparison. The generic
        ``transitions/`` POST does pass a loader and therefore matches a list
        properly.
        """
        return _coerce_expected_version(
            self.resolve_expected_version(request, data)
        )

    def _fold_flat_extended_attributes(self, request: Request) -> None:
        """Move definition-declared extended values from the top level into ``custom_fields``.

        #2332: the resolved attribute definition advertises ``kind="extended"``
        attributes as editable form fields, but the write contract only carries
        them nested in ``custom_fields``. A generic renderer built from the
        definition therefore sent them flat and got ``400 Unknown field
        'difficulty'.`` on a field the definition had just offered. The model
        does support the value (``Artifact.custom_fields`` is the extended
        carrier), so the write path accepts the advertised shape instead of the
        definition having to stop advertising real attributes.

        Runs once per write request, before any serializer sees the payload, so
        create and update share it and no endpoint needs its own copy. An
        explicit flat value wins over the same key in the ``custom_fields`` bag
        (the more specific input wins, like a form field over a raw JSON editor).
        A name the definition does not declare is left alone and keeps the
        existing unknown-field 400.

        Only JSON-ish mutable bodies are folded. An immutable ``QueryDict``
        (form/multipart) is left untouched: it cannot be rewritten in place, and
        such a client can already use ``custom_fields`` explicitly.
        """
        if request.method not in {"POST", "PUT", "PATCH"}:
            return
        if getattr(self, "action", None) not in {"create", "update", "partial_update"}:
            return
        item_type = getattr(self, "attribute_item_type", None)
        if not item_type:
            return
        data = getattr(request, "data", None)
        if not isinstance(data, dict) or not data:
            return
        if getattr(data, "_mutable", True) is False:
            return
        # Cheap pre-check: only a key the serializer does not declare can be a
        # flat extended attribute. Avoids a definition resolve on every write.
        serializer_cls = getattr(self, "serializer_class", None)
        declared: set[str] = set()
        if serializer_cls is not None:
            try:
                declared = set(serializer_cls().fields)
            except Exception:  # noqa: BLE001 - a serializer that cannot be
                # instantiated bare is not this guard's concern; the handler
                # reports its own error.
                declared = set()
        candidates = [
            name
            for name in data
            if name not in declared and name not in _ALWAYS_ALLOWED_PATCH_FIELDS
        ]
        if not candidates:
            return
        from persistence.tenancy import TenantContext, TenantContextNotSetError

        try:
            TenantContext.get_tenant()
        except TenantContextNotSetError:
            # No tenant scope (a view called directly, without the middleware):
            # the definition gateway cannot resolve anything, and arming one
            # here would leak into the rest of the request. Leave the payload
            # untouched - the serializer path still rejects unknown fields.
            return
        try:
            ctx = get_auth_context(request)
        except Exception:  # noqa: BLE001 — no identity, nothing to resolve
            return
        workspace_id = data.get("workspace_id")
        if workspace_id is None:
            pk = (getattr(self, "kwargs", None) or {}).get("pk")
            workspace_id = self._resolve_workspace_id(pk, ctx)  # type: ignore[attr-defined]
        if workspace_id is None:
            return
        try:
            workspace_id = UUID(str(workspace_id))
        except (TypeError, ValueError, AttributeError):
            return

        from application.artifact_attribute_gateway import ArtifactAttributeGateway

        try:
            definition = ArtifactAttributeGateway().resolve_definition(
                ctx, item_type, workspace_id
            )
        except Exception:  # noqa: BLE001 - the fold is opportunistic: no
            # advertised contract means the write keeps its current shape (the
            # unknown-field rejection still guards it). This covers a malformed or
            # foreign definition as well as environments without DB access
            # (isolated view unit tests) - none of them may turn a write into a 500.
            return

        extended = {
            attribute["name"]
            for attribute in definition["attributes"]
            if attribute["kind"] == "extended" and attribute["type"] != "widget"
        }
        flat = {
            name: data[name] for name in list(data) if name in extended
        }
        if not flat:
            return
        current = data.get("custom_fields")
        if current is not None and not isinstance(current, dict):
            # Let the serializer report the malformed bag; do not hide it by
            # replacing it here.
            return
        merged = dict(current or {})
        for name, value in flat.items():
            data.pop(name)
            merged[name] = value
        data["custom_fields"] = merged

    def _validate_attribute_definition(
        self,
        ctx: Any,
        workspace_id: Any,
        changed_fields: dict,
        existing: dict | None,
    ) -> Response | None:
        """Validate a payload against the resolved AttributeDefinition.

        Returns a 400 ``Response`` on violation and ``None`` when clean, so
        callers stay a single ``if``.

        Delegates to ``ArtifactAttributeGateway.validate`` — a thin,
        behaviour-preserving forward to the identical
        ``AttributeDefinitionService.validate_artifact_fields`` — so REST and
        MCP share exactly one attribute-validation entry point (Epic #934 /
        WS1 #935, ADR-004).

        Every "cannot decide" outcome degrades to ``None`` rather than to an
        error, because this guard runs *before* the ViewSet's own service call
        and must never pre-empt that call's authoritative answer:

        * no ``attribute_item_type`` / no workspace id → not an artifact write;
        * ``AttributeDefinitionNotFound`` → the bootstrap has not been run for
          this workspace's preset (or the type is outside the bootstrapped
          ten). An unconfigured deployment must stay usable, so validation is a
          no-op rather than a wall in front of every write;
        * ``CrossTenantWorkspaceError`` → the payload names another tenant's
          workspace. The service below answers that with the established 403;
          raising out of here instead would turn it into an uncaught 500.

        ``AttributeSchemaError`` (the stored definition itself is malformed —
        ledger item (e)) IS reported, as a 400 naming the offending attribute.
        It is not in ``_EXC_TO_HTTP``, so letting it escape would produce a 500
        with the generic "An internal error occurred." message, i.e. an
        admin-fixable configuration problem rendered as a server fault.
        """
        from application.artifact_attribute_gateway import ArtifactAttributeGateway
        from application.attribute_definition_service import (
            AttributeDefinitionNotFound,
            AttributeSchemaError,
            FieldValidationError,
        )
        from presets.exceptions import CrossTenantWorkspaceError
        from rest_api.serializers import build_error_response, detect_lang

        if not self.attribute_item_type or workspace_id is None:
            return None
        details: list[dict[str, Any]]
        try:
            gateway = ArtifactAttributeGateway()
            gateway.validate(
                ctx, self.attribute_item_type, workspace_id, changed_fields, existing
            )
            # WS2 review #936 (Major 2): the DB-free definition check cannot
            # tell an unknown/foreign-tenant actor UUID from a valid one, so the
            # Artifact-level owner/reporter references are resolved here — before
            # the ViewSet's own service call creates the row — and an
            # unresolvable actor is reported as a normal field validation error.
            gateway.validate_actor_system_fields(
                ctx, self.attribute_item_type, workspace_id, changed_fields
            )
        except (AttributeDefinitionNotFound, CrossTenantWorkspaceError):
            return None
        except FieldValidationError as exc:
            details = [
                {"field": name, "errors": messages}
                for name, messages in sorted(exc.errors.items())
            ]
            message = "; ".join(
                f"{d['field']}: {', '.join(d['errors'])}" for d in details
            )
        except AttributeSchemaError as exc:
            details = [{"field": "attribute_definition", "errors": list(exc.errors)}]
            message = (
                "The attribute definition for this workspace is malformed: "
                + "; ".join(exc.errors)
            )
        else:
            return None
        return Response(
            build_error_response(
                "VALIDATION_ERROR",
                detect_lang(self.request),
                details=details,
                message=message,
            ),
            status=status.HTTP_400_BAD_REQUEST,
        )

    def _resolve_workspace_id(self, pk: str | None, ctx: Any) -> UUID | None:
        """Workspace of the row under edit, or ``None`` when it cannot be resolved.

        Reuses the ViewSet's own ``_resolve_workflow_target`` getter so there is
        no second lookup path to keep in sync. That getter returns the tuple
        ``(item_id, workspace_id)`` and raises ``NotFoundError`` /
        ``PermissionDeniedError`` / ``ValueError`` — all of which are swallowed
        here on purpose: the handler that called us re-runs the same lookup
        immediately afterwards and is the one that owns the 403/404 answer.
        """
        if pk is None:
            return None
        try:
            _item_id, workspace_id = self._resolve_workflow_target(pk, ctx)
        except Exception:  # noqa: BLE001 — the handler below reports the real error
            return None
        return workspace_id

    def _resolve_workflow_target(self, pk: str, ctx: Any) -> tuple[UUID, UUID]:
        """Return ``(item_id, workspace_id)`` for the entity identified by *pk*.

        Must raise ``NotFoundError`` / ``PermissionDeniedError`` when the entity
        is missing or inaccessible, and ``ValueError`` on a malformed pk.
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} must implement _resolve_workflow_target"
        )

    def _serialize_after_transition(self, item_id: UUID, ctx: Any) -> dict | None:
        """Override to embed refreshed entity data in the transition POST response.

        Returning ``None`` (the default) yields the bare state envelope
        ``{id, previous_state, new_state}``.
        """
        return None

    @action(detail=True, methods=["get", "post"], url_path="transitions")
    def transitions(self, request: Request, pk: str, **kwargs: Any) -> Response:
        """Workflow transitions for a workflow-backed entity (REQ-143).

        GET  → ``{current_state, version, states, allowed_transitions[]}`` — the
               moves allowed from the current state, plus the item's workflow
               revision. Drives a transition-aware UI.

        POST → body ``{target_state, change_reason?, credential?,
               expected_version?}``; performs the transition through the
               WorkflowEngine (role / change_reason / signature gates
               enforced) and returns the new state envelope, optionally with
               the refreshed entity embedded.

        Revision precondition (CR-08) — READ THIS BEFORE USING ``If-Match``
        ==============================================================
        On this route, ``If-Match`` and the body's ``expected_version`` denote
        the **WorkflowItemState revision** (the ``version`` returned by both
        responses below), NOT the entity's HTTP ETag. Three consequences, all
        deliberate and all easy to get wrong:

        * It is **not derivable**. Nothing in the workflow graph, the item's
          fields or the ETag reveals it. The only sources are the ``version``
          key of these two responses and the workflow-state endpoint. A client
          cannot compute or reconstruct it — it must have been handed one.
        * It is **not the entity ETag**. On ``PATCH /requirements/{id}/`` an
          ``If-Match`` carries the *entity* version and a mismatch answers
          **412 Precondition Failed**; here the same header carries the
          *workflow* revision and a mismatch answers **409 CONFLICT**. Same
          header, two different things, two different status codes, on two
          routes of the same resource. An intermediary that normalises 412 to
          409 (or vice versa) will silently mis-handle one of them.
        * The embedded refreshed entity keeps its OWN version, namespaced under
          its own key (e.g. ``body["requirement"]["version"]``). That is the
          entity version for a subsequent ``PATCH`` — a different number with a
          different meaning from the top-level ``body["version"]`` above.

        Omitting both stays supported and is last-writer-wins: a caller that
        asserts no revision is never rejected for a lost race, it just
        overwrites whatever the winner committed. Sending a non-numeric revision
        is a 400, not a permanent 409. A *malformed* ``If-Match`` (blank,
        unquoted, unbalanced quotes, garbage inside a list) is likewise a 400
        ``INVALID_IF_MATCH`` on both routes — the header never parsed, so the
        precondition was never evaluated (GH-1396).
        """
        # Imported lazily to avoid a circular import: rest_api.serializers now
        # imports WorkflowStateSerializerMixin from this package at module
        # load time (Datenmodell-Konsolidierung), so a top-level import here
        # would run before rest_api.serializers finishes initializing.
        from rest_api.serializers import build_error_response, detect_lang

        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            item_id, workspace_id = self._resolve_workflow_target(pk, ctx)
        except NotFoundError as exc:
            return self._error(exc, lang)
        except PermissionDeniedError as exc:
            return self._error(exc, lang)
        except ValueError:
            return Response(
                build_error_response("NOT_FOUND", lang),
                status=status.HTTP_404_NOT_FOUND,
            )

        facade = WorkflowFacade()

        if request.method.upper() == "GET":
            avail = facade.get_available_transitions(
                item_id=item_id,
                ctx=ctx,
                item_type=self.workflow_item_type,
                workspace_id=workspace_id,
            )
            # REQ-169: surface the EFFECTIVE change_reason requirement. When the
            # workspace preset mandates a change_reason (Extended rigor), the
            # facade's global gate (WorkflowFacade._check_change_reason) rejects
            # every empty-reason transition regardless of the per-transition flag.
            # If the GET response only reported the per-transition flag, the UI
            # would hide the textarea for those transitions and POST an empty
            # reason that the facade then blocks. Report the OR of both so the UI
            # always collects a reason when it will actually be required.
            preset_requires = get_preset_policy_service().is_change_reason_required(
                str(workspace_id)
            )
            return Response(
                {
                    "current_state": avail.current_state,
                    # M3: the revision the client echoes back as
                    # ``expected_version`` / ``If-Match`` on the POST.
                    "version": resolve_workflow_version(
                        item_id, self.workflow_item_type, workspace_id
                    ),
                    "states": list(avail.states),
                    "allowed_transitions": [
                        {
                            "target_state": t.to_state,
                            "requires_change_reason": (
                                t.requires_change_reason or preset_requires
                            ),
                            "signature_gate": t.signature_gate,
                        }
                        for t in avail.transitions
                    ],
                    "proposed_by": resolve_proposed_by(
                        avail.current_state,
                        item_id,
                        self.workflow_item_type,
                        workspace_id,
                    ),
                }
            )

        # POST → perform the transition.
        target_state = request.data.get("target_state")
        if not target_state:
            return Response(
                build_error_response(
                    "VALIDATION_ERROR", lang, message="target_state is required"
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        change_reason = request.data.get("change_reason", "") or ""
        credential = request.data.get("credential", "") or ""
        # CR-08: forward the revision the client claims to have seen. The
        # authoritative compare stays inside the engine's row-locked
        # transaction (this view never compares anything itself), but the claim
        # must be forwarded at all — before this, a stale `expected_version` /
        # `If-Match` on this route was silently dropped and the transition
        # went through as if the client had never asserted a revision.
        try:
            expected_version = _coerce_expected_version(
                self.resolve_expected_version(
                    request,
                    request.data,
                    # GH-1396: a tag list has to be compared against the revision
                    # this route actually guards — the WorkflowItemState
                    # revision, not the entity ETag.
                    current=lambda: _WorkflowRevision(
                        resolve_workflow_version(
                            item_id, self.workflow_item_type, workspace_id
                        )
                    ),
                )
            )
        except InvalidIfMatch as exc:
            # GH-1396: malformed header → 400. Evaluated preconditions keep the
            # CR-08 conflict below; only the parse failure is a request defect.
            return Response(
                build_error_response(
                    "INVALID_IF_MATCH",
                    lang,
                    details=[{"reason": exc.reason}] if exc.reason else None,
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except IfMatchMismatch:
            # CR-08: on this route a lost precondition is a 409 CONFLICT, never
            # the 412 the ETag endpoints answer for the same header.
            return Response(
                build_error_response("CONFLICT", lang),
                status=status.HTTP_409_CONFLICT,
            )
        except ValueError as exc:
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message=str(exc)),
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            result = facade.transition(
                item_id=item_id,
                target_state=target_state,
                change_reason=change_reason,
                ctx=ctx,
                credential=credential,
                item_type=self.workflow_item_type,
                workspace_id=workspace_id,
                expected_version=expected_version,
            )
        except Exception as exc:  # noqa: BLE001 — _error logs + maps uniformly
            return self._error(exc, lang)

        body: dict[str, Any] = {
            "id": pk,
            "previous_state": result.previous_state,
            "new_state": result.new_state,
            # M3: the revision AFTER this transition — i.e. the value the client
            # sends as ``expected_version``/``If-Match`` on its NEXT call. A
            # client that had to re-GET after every successful write to learn it
            # could not hold a precondition across a read-modify-write at all.
            "version": resolve_workflow_version(
                item_id, self.workflow_item_type, workspace_id
            ),
        }
        embedded = self._serialize_after_transition(item_id, ctx)
        if embedded is not None:
            body.update(embedded)
        return Response(body)

    @action(detail=True, methods=["post"], url_path="reactivate")
    def reactivate(self, request: Request, pk: str, **kwargs: Any) -> Response:
        """POST ``reactivate/`` — undo a soft-delete (GH-443).

        DELETE on these entities is a soft-delete: the row survives with
        ``status="outdated"``. This restores it to the state it held
        immediately before the delete, and is the only way back — "outdated"
        is a system state outside every preset's state list, so
        ``POST .../transitions/`` cannot leave it.

        Responses:
            200 ``{id, previous_state, new_state}`` (plus the refreshed entity
                when the ViewSet embeds one, exactly as ``transitions/`` does),
            400 when the item is not currently outdated,
            403 without the write role,
            404 when the item does not exist.
        """
        from rest_api.serializers import build_error_response, detect_lang  # see transitions()

        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            item_id, workspace_id = self._resolve_workflow_target(pk, ctx)
        except NotFoundError as exc:
            return self._error(exc, lang)
        except PermissionDeniedError as exc:
            return self._error(exc, lang)
        except ValueError:
            return Response(
                build_error_response("NOT_FOUND", lang),
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            result = WorkflowFacade().reactivate(
                item_id=item_id,
                ctx=ctx,
                item_type=self.workflow_item_type,
                workspace_id=workspace_id,
            )
        except Exception as exc:  # noqa: BLE001 — _error logs + maps uniformly
            return self._error(exc, lang)

        body: dict[str, Any] = {
            "id": pk,
            "previous_state": result.previous_state,
            "new_state": result.new_state,
        }
        embedded = self._serialize_after_transition(item_id, ctx)
        if embedded is not None:
            body.update(embedded)
        return Response(body)

    @action(detail=True, methods=["get"], url_path="workflow-history")
    def workflow_history(self, request: Request, pk: str, **kwargs: Any) -> Response:
        """GET ``workflow-history/`` — transition audit trail (REQ-144).

        Returns the append-only WorkflowHistoryEntry list for this entity,
        oldest first: actor, from/to state, change_reason, timestamp, and whether
        the transition was signature-sealed. The seal value itself is never
        exposed — only a ``sealed`` boolean.
        """
        from rest_api.serializers import build_error_response, detect_lang  # see transitions()

        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            item_id, workspace_id = self._resolve_workflow_target(pk, ctx)
        except NotFoundError as exc:
            return self._error(exc, lang)
        except PermissionDeniedError as exc:
            return self._error(exc, lang)
        except ValueError:
            return Response(
                build_error_response("NOT_FOUND", lang),
                status=status.HTTP_404_NOT_FOUND,
            )

        facade = WorkflowFacade()
        entries = facade.get_history(
            item_id=item_id,
            ctx=ctx,
            item_type=self.workflow_item_type,
            workspace_id=workspace_id,
        )
        return Response(
            [
                {
                    "id": str(entry.id),
                    "from_state": entry.from_state,
                    "to_state": entry.to_state,
                    "actor": entry.transitioned_by,
                    "change_reason": entry.change_reason,
                    "transitioned_at": entry.transitioned_at.isoformat(),
                    "sealed": bool(entry.signature_seal),
                }
                for entry in entries
            ]
        )

    def _current_status(self, pk: str, ctx: Any) -> str | None:
        """Return the entity's current status, as the GET representation reports it.

        Resolved through :mod:`workflow.state_reader` — the single status
        projection the artifact serializers themselves use
        (``WorkflowStateSerializerMixin``), so the guard compares against the
        same value the client just read via GET.

        It used to be read off the persistence row
        (``getattr(row, "status", None)``) in per-ViewSet overrides. That broke
        silently once the denormalized ``status`` column was dropped
        (Datenmodell-Konsolidierung Task 12): every lookup returned ``None``,
        which this method documents as "cannot determine" and which therefore
        made the ``status`` branch of :meth:`_validate_patch_payload` accept
        *any* status change without applying it — #915's hollow 200. The
        per-ViewSet copies are gone; this one implementation is the shared
        source of truth.

        Returns ``None`` only when the state genuinely cannot be read (or the
        ViewSet forgot ``workflow_item_type``); callers then fall back to
        accepting-and-ignoring the field, because losing the rest of the payload
        is the worse failure.
        """
        if not self.workflow_item_type:
            return None
        try:
            from workflow import state_reader

            state = state_reader.current_state(self.workflow_item_type, UUID(pk))
            # No ``WorkflowItemState`` row (e.g. a definition-less workspace)?
            # Report the same fallback the serializer/GET uses, so a change
            # away from it is still recognised as a change.
            return state or state_reader.initial_state(self.workflow_item_type)
        except Exception:  # noqa: BLE001 — never let a status probe break the PATCH
            return None

    def _validate_patch_payload(
        self,
        request: Request,
        lang: str,
        *,
        serializer_cls: type | None = None,
        pk: str | None = None,
        ctx: Any = None,
        omit_fields: frozenset[str] = frozenset(),
    ) -> Response | None:
        """Validate PATCH field names; return a 400 Response or ``None`` if OK.

        Three rules, all reported as field-level errors in the standard error
        envelope so a client can point at the offending key:

        ``status`` (#263 / QA-123)
            Status only moves through the WorkflowEngine
            (``POST .../transitions/``). A payload whose ``status`` *equals* the
            current one changes nothing, so it is accepted and the field
            ignored — the UI detail panels resend the whole form and the
            previous blanket rejection threw away the description the user had
            just typed. A *differing* status is still refused, so a real status
            change can never be silently swallowed.

        Protected fields (#269, finding 5)
            Server-owned or privilege-shaped keys (``workspace_id``,
            ``is_admin``, ``version``, ...) used to be dropped by DRF without a
            word while the request still reported 200 — a cross-workspace move
            or a mass-assignment attempt looked like it had succeeded.

        Unknown fields (#269, finding 5)
            A key the serializer does not declare (a typo, or ``title`` on
            glossary, which uses ``term``) used to return 200 and bump
            ``version`` although nothing was written. Rejecting it keeps
            ``version`` an honest change counter.

        A fourth rule runs only after those three pass: the payload is checked
        against the workspace's resolved AttributeDefinition (spec section 5),
        which is where ``required``, per-type and ``validation``-rule
        violations are reported. It runs last so a structural problem is still
        reported as one, and so the definition lookup is skipped for a request
        that was going to be rejected anyway.

        ``omit_fields`` hides names from that fourth rule only. A caller that
        has already established "this value is an unchanged echo" (Risk
        ``severity``, #1707) uses it so an ``editable="automation"`` attribute
        does not reject a resent form that carries no change. Structural rules
        above still see the field.
        """
        from rest_api.serializers import build_error_response  # see transitions()

        data = request.data
        if not isinstance(data, dict):
            return None

        known: set[str] = set(_ALWAYS_ALLOWED_PATCH_FIELDS)
        if serializer_cls is not None:
            # Instantiated without context on purpose: that yields the
            # unfiltered field superset, so a field merely hidden by the
            # workspace's rigor preset is not mistaken for an unknown one.
            known |= set(serializer_cls().fields)

        errors: list[dict[str, Any]] = []
        for field in data:
            if field == "status":
                exposed = "status" in known
                current = None
                if exposed and pk is not None:
                    try:
                        current = self._current_status(pk, ctx)
                    except Exception:  # noqa: BLE001 — never mask the PATCH itself
                        current = None
                if exposed and (current is None or _same_status(data[field], current)):
                    # Either a verbatim echo of the current status, or a status
                    # we could not read back. Both are accepted and ignored:
                    # discarding the rest of the payload (#263) is the worse
                    # outcome, and the response body still reports the real,
                    # unchanged status.
                    continue
                errors.append(
                    {
                        "field": "status",
                        "errors": [
                            "status cannot be changed via PATCH; use "
                            "POST .../transitions/ with a target_state "
                            "instead."
                        ],
                    }
                )
                continue
            if field in _PROTECTED_PATCH_FIELDS:
                errors.append(
                    {
                        "field": field,
                        "errors": [f"'{field}' is read-only and cannot be set via PATCH."],
                    }
                )
                continue
            if field not in known:
                errors.append(
                    {"field": field, "errors": [f"Unknown field '{field}'."]}
                )

        if errors:
            # Keep a human-readable summary in ``message`` as well: the detail
            # panels surface ``error.message`` directly in their save alert, so
            # field-only errors would degrade into a generic "validation error".
            summary = (
                errors[0]["errors"][0]
                if len(errors) == 1
                else "Invalid fields: "
                + ", ".join(str(e["field"]) for e in errors)
            )
            return Response(
                build_error_response(
                    "VALIDATION_ERROR", lang, details=errors, message=summary
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        # ``existing`` is a presence marker, not the row's values: it selects
        # UPDATE semantics in ``validate_values`` (only the fields the request
        # actually carries are checked), which is all that distinction needs.
        attribute_payload = (
            {k: v for k, v in data.items() if k not in omit_fields}
            if omit_fields
            else dict(data)
        )
        return self._validate_attribute_definition(
            ctx, self._resolve_workspace_id(pk, ctx), attribute_payload, {"__exists__": True}
        )

    @staticmethod
    def _error(exc: Exception, lang: str) -> Response:
        """Translate a service exception into the standard error Response.

        Delegates to ``rest_api.views._service_error_response`` (single source of
        truth for the exception→HTTP mapping). Imported lazily to avoid a circular
        import: ``rest_api.views`` imports this mixin at module load time.
        """
        from rest_api.views import _service_error_response

        return _service_error_response(exc, lang)
