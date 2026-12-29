"""COMP-AS-048 BulkUpdateService — transactional multi-artifact write (R3.1).

leaf_id : COMP-AS-048
req_id  : REQ-L2-AS-001 (single entry point), REQ-L2-AS-018 (ACID),
          REQ-L2-AS-021 (auth), REQ-L2-AS-004 (optimistic lock)

One request, many artifacts, **all or nothing**. The editable document view (and
the table view it shares this contract with) saves a page of rows at once; a
per-row PATCH loop would leave the user with a half-saved page and no way to tell
which half. This service is that batch write path:

* :meth:`BulkUpdateService.apply` takes the entries, resolves each
  ``artifact_id`` to its typed row and calls **that type's own service** — the
  dispatch table is explicit, never a generic ``ArtifactService.update_artifact``
  (the generic path cannot write content fields such as a document ``body``).
* A single failure aborts: the enclosing transaction is rolled back, so a batch
  with one bad entry writes *nothing*, and the result names the offending entry
  by ``index`` so the client can mark the row instead of re-reading the page.
  The one exception is an entry refused by a ``block`` reaction rule: only that
  entry is left out (SPEC-reaction-rules 4.1).

Nothing is pre-validated field by field. The typed services are the truth: they
own the freeze gate, the change-reason policy, the syntax rules and the
optimistic-lock compare, and running those twice in two places is how the two
answers eventually disagree. The only checks here are the ones a service cannot
make, because they are about the *batch*:

* the shape and size of the entry list (:data:`MAX_ENTRIES`),
* whether the target artifact exists, is in the requested workspace, and has a
  type this service knows how to write,
* whether the field names an entry sends are ones the type's update method
  actually accepts (otherwise the service call would raise ``TypeError`` — a
  500 for a client typo, the exact silent-drop class issue #851 closed for REST).

Contract (see ``docs/superpowers/plans/2026-11-15-document-view-on-document.md``
and ``docs/superpowers/specs/2026-11-14-document-view-on-document-design.md``)::

    BulkEntry(artifact_id, expected_version, fields)
    BulkUpdateResult(updated=[{artifact_id, version}], errors=[{index, artifact_id,
                     code, message, field?}])

Error codes are the ones the transports already publish, so REST/MCP map them
without a second vocabulary: ``NOT_FOUND``, ``WORKSPACE_MISMATCH``,
``UNSUPPORTED_ARTIFACT_TYPE``, ``UNKNOWN_FIELD``, ``CONFLICT`` (stale
``expected_version``), ``FIELD_FROZEN``, ``WORKFLOW_FROZEN``,
``PERMISSION_DENIED``, ``RULE_BLOCKED``, ``VALIDATION_ERROR``.

Bulk *transition* (Tabellenansicht plan, slice 2)
-------------------------------------------------
:meth:`BulkUpdateService.bulk_transition` is the second, deliberately different
batch shape the table view needs: "move the selected rows to one state". It is
**partial success by design** (spec §3.2), because a state graph legitimately
refuses a subset (a draft may go to ``approved``, an already released row may
not) and the user's selected page must not be all-or-nothing there.

It never writes ``status``. Every id runs through the owning transition path:
for Documents that is :meth:`application.document_service.DocumentService.transition_status`
so the F-1/F-5 freeze side effects apply (issue #1981); for every other type it
is :meth:`application.workflow_facade.WorkflowFacade.transition`. Both are the
normal per-artifact gate: the workspace's graph decides whether the edge exists,
the preset/transition roles decide who may take it, the change-reason policy and
signature gates apply per item, and the audit/history rows come from the same
code path a single transition uses. The service adds only what a service cannot
delegate: the 100-id bound, the derived workspace, the per-workspace role fence
(the request names no workspace, so ``ctx.active_roles`` is the tenant-wide
union — using it as-is would let an editor of workspace B transition A's rows)
and the ``artifact_id`` → typed-row-id translation.

Contract::

    BulkTransitionResult(transitioned=[{artifact_id, state}],
                         failed=[{index, artifact_id, code, message}])

Architecture:
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/
    L2_ApplicationServiceSystem_Architecture.md  (ADR-AS-01 single entry point)
"""
from __future__ import annotations

import dataclasses
import inspect
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from django.db import transaction

from application.base import (
    ChangeImpactGateError,
    FieldFrozenError,
    NotFoundError,
    OptimisticLockError,
    PermissionDeniedError,
    ServiceBase,
    ValidationError,
    WorkflowFrozenError,
)
from application.document_service import DocumentService
from application.reaction_rules.engine import RuleBlocked
from application.requirement_service import RequirementService
from auth_tenancy.context import AuthContext
from persistence.artifact_backing import ARTIFACT_TYPE_MODELS
from persistence.models import Artifact, Document, Requirement
from persistence.transactions import atomic_transaction

logger = logging.getLogger(__name__)

#: Upper bound for one batch. A page of an editable document / table is a few
#: dozen rows; 100 is generous enough for a "select all on this page" flow while
#: keeping the write transaction short enough that a conflict stays an exception
#: rather than the normal case. Over the limit is a *request* defect (400), not a
#: business conflict.
MAX_ENTRIES: int = 100

#: ``item_type`` -> the unbound write method of the service that owns that type.
#:
#: Deliberately explicit and deliberately short: a type joins the bulk surface
#: only together with its own service. There is **no** fallback to
#: ``ArtifactService.update_artifact`` — the generic path writes artifact
#: metadata, not the content fields an editor sends, so a silent fallback would
#: answer 200 for a write that changed nothing.
UPDATE_DISPATCH: Mapping[str, Callable[..., Any]] = {
    "Document": DocumentService.update_document,
    "Requirement": RequirementService.update_requirement,
}

#: ``item_type`` -> the service instance factory for :data:`UPDATE_DISPATCH`.
_SERVICE_FACTORY: Mapping[str, Callable[[], ServiceBase]] = {
    "Document": DocumentService,
    "Requirement": RequirementService,
}

#: ``item_type`` -> the typed row model backing the artifact. Used to translate
#: the caller-facing ``artifact_id`` into the id its service expects.
_ITEM_MODEL: Mapping[str, Any] = {
    "Document": Document,
    "Requirement": Requirement,
}

#: Dispatch argument names an entry may **not** set: the target id and the auth
#: context are positional, ``expected_version`` comes from the entry itself (a
#: second, contradicting value inside ``fields`` would be ambiguous), and ``self``
#: is bound by the call.
_RESERVED_FIELDS: frozenset[str] = frozenset(
    {"self", "ctx", "expected_version", "document_id", "requirement_id"}
)


def _accepted_fields(update: Callable[..., Any]) -> frozenset[str]:
    """Return the keyword names *update* accepts, minus :data:`_RESERVED_FIELDS`."""
    return frozenset(
        name
        for name, parameter in inspect.signature(update).parameters.items()
        if name not in _RESERVED_FIELDS
        and parameter.kind
        in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
    )


#: ``item_type`` -> the field names its update method accepts. Built once at
#: import time from the real signatures, so adding a parameter to a service
#: immediately accepts it here and a removed one stops being accepted.
ACCEPTED_FIELDS: Mapping[str, frozenset[str]] = {
    item_type: _accepted_fields(update) for item_type, update in UPDATE_DISPATCH.items()
}


@dataclass(frozen=True)
class BulkEntry:
    """One requested write: which artifact, at which version, with which fields.

    Attributes:
        artifact_id: UUID of the backing ``Artifact`` (the id every transport and
            trace link uses, *not* the typed row's own id).
        expected_version: Caller's last-seen ``version`` of the typed row. Stale
            means "someone else wrote in between" and aborts the whole batch with
            ``CONFLICT``.
        fields: Service keyword arguments, e.g. ``{"title": "...", "body": "..."}``
            — ``change_reason`` and ``custom_fields`` included when the caller
            needs them.
    """

    artifact_id: UUID
    expected_version: int
    fields: Mapping[str, Any]


@dataclass(frozen=True)
class BulkUpdateResult:
    """Outcome of :meth:`BulkUpdateService.apply`.

    ``updated`` lists exactly what was written. Any error but ``RULE_BLOCKED``
    rolls the whole batch back, so ``updated`` is empty then.
    """

    updated: tuple[Mapping[str, Any], ...]
    errors: tuple[Mapping[str, Any], ...]

    @property
    def ok(self) -> bool:
        """True when every entry was written."""
        return not self.errors

    def to_dict(self) -> dict[str, list[Mapping[str, Any]]]:
        """Return the transport payload (``{"updated": [...], "errors": [...]}``)."""
        return {"updated": list(self.updated), "errors": list(self.errors)}


#: Upper bound for one bulk transition, deliberately the same page size as
#: :data:`MAX_ENTRIES`: the table view selects at most a page. Over the limit is
#: a *request* defect (400), not a business refusal.
MAX_TRANSITION_IDS: int = 100


@dataclass(frozen=True)
class BulkTransitionResult:
    """Outcome of :meth:`BulkUpdateService.bulk_transition`.

    Unlike :class:`BulkUpdateResult` a non-empty ``failed`` list does **not**
    mean nothing happened: bulk transition is partial-success by contract
    (spec §3.2), so ``transitioned`` lists exactly the rows that moved and
    ``failed`` names every row the graph/gate refused, by index.
    """

    transitioned: tuple[Mapping[str, Any], ...]
    failed: tuple[Mapping[str, Any], ...]

    @property
    def ok(self) -> bool:
        """True when every requested row was transitioned."""
        return not self.failed

    def to_dict(self) -> dict[str, list[Mapping[str, Any]]]:
        """Return the transport payload (``{"transitioned": [...], "failed": [...]}``)."""
        return {"transitioned": list(self.transitioned), "failed": list(self.failed)}



class _EntryRejected(Exception):
    """Internal: one entry cannot be written; carries its public error payload."""

    def __init__(
        self, code: str, message: str, *, field: str | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field


def _error_payload(
    index: int,
    artifact_id: UUID | None,
    code: str,
    message: str,
    *,
    field: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one ``errors[]`` entry (the shape both transports publish)."""
    payload: dict[str, Any] = {
        "index": index,
        "artifact_id": str(artifact_id) if artifact_id is not None else None,
        "code": code,
        "message": message,
    }
    if field is not None:
        payload["field"] = field
    if details:
        payload["details"] = dict(details)
    return payload


def _first_field(details: Any) -> str | None:
    """Return the first offending field name from a domain error's ``details``.

    ``FieldFrozenError`` carries ``[{"field": "title"}, …]`` and the attribute
    gateway's ``ValidationError`` carries ``[{"field": …, "errors": […]}]``; both
    let the client highlight the input instead of only showing a sentence.
    """
    if isinstance(details, list):
        for item in details:
            if isinstance(item, Mapping) and item.get("field"):
                return str(item["field"])
    if isinstance(details, Mapping) and details.get("field"):
        return str(details["field"])
    return None


def _entry_error(index: int, entry: Any, exc: Exception) -> dict[str, Any]:
    """Translate a typed-service exception into its ``errors[]`` entry.

    The mapping is by ``isinstance`` in specificity order because most of these
    are ``ValidationError`` subclasses that carry their own code; the exact-type
    dispatch used by the REST error table does not apply here (this is a
    per-entry report, not a response status).
    """
    artifact_id = getattr(entry, "artifact_id", None)
    if isinstance(exc, OptimisticLockError):
        return _error_payload(index, artifact_id, "CONFLICT", str(exc))
    if isinstance(exc, FieldFrozenError):
        return _error_payload(
            index,
            artifact_id,
            "FIELD_FROZEN",
            str(exc),
            field=_first_field(getattr(exc, "details", None)),
        )
    if isinstance(exc, WorkflowFrozenError):
        return _error_payload(index, artifact_id, "WORKFLOW_FROZEN", str(exc))
    if isinstance(exc, PermissionDeniedError):
        return _error_payload(index, artifact_id, "PERMISSION_DENIED", str(exc))
    if isinstance(exc, NotFoundError):
        return _error_payload(index, artifact_id, "NOT_FOUND", str(exc))
    if isinstance(exc, RuleBlocked):
        return _error_payload(
            index, artifact_id, RuleBlocked.code, str(exc), details=exc.details
        )
    if isinstance(exc, ValidationError):
        return _error_payload(
            index,
            artifact_id,
            "VALIDATION_ERROR",
            str(exc),
            field=_first_field(getattr(exc, "details", None)),
        )
    # Not a domain refusal: a bug, not a caller error. Let it escape so the
    # transaction rolls back and the defect is visible instead of being reported
    # as a tidy per-entry message.
    raise exc


def _transition_error(
    index: int, artifact_id: UUID, exc: Exception
) -> dict[str, Any] | None:
    """Translate a facade refusal into its ``failed[]`` entry.

    Returns ``None`` for an exception that is not a domain refusal, so the
    caller re-raises it instead of reporting a bug as a tidy per-row message.

    Mapping (the four codes the plan fixes for this path; a ``ValidationError``
    subclass such as ``DocumentGateFailedError`` is still bad input for the
    requested edge, so it lands on ``VALIDATION_ERROR``):
    ``PermissionDeniedError`` → ``FORBIDDEN``, ``OptimisticLockError`` →
    ``CONFLICT``, ``NotFoundError`` → ``NOT_FOUND``, everything the workflow
    facade raises (already remapped to ``ValidationError``/``PermissionDeniedError``/
    ``OptimisticLockError``) → the matching code above.

    Design §4.5 / plan S5.3 deliberate deviation: a structured change-impact
    gate refusal keeps this envelope's four-code contract (``VALIDATION_ERROR``)
    and publishes its own code in ``details.change_impact_code`` — the gate
    codes never replace the envelope code on this path.
    """
    if isinstance(exc, PermissionDeniedError):
        return _error_payload(index, artifact_id, "FORBIDDEN", str(exc))
    if isinstance(exc, OptimisticLockError):
        return _error_payload(index, artifact_id, "CONFLICT", str(exc))
    if isinstance(exc, NotFoundError):
        return _error_payload(index, artifact_id, "NOT_FOUND", str(exc))
    if isinstance(exc, ChangeImpactGateError):
        # The gate codes appear in the *details*, not as the entry code: the
        # bulk path publishes exactly four codes (spec §3.2), and widening that
        # envelope would be a breaking transport change.
        details = {"change_impact_code": exc.error_code}
        details.update(getattr(exc, "details", None) or {})
        return _error_payload(
            index, artifact_id, "VALIDATION_ERROR", str(exc), details=details
        )
    if isinstance(exc, RuleBlocked):
        # SPEC-reaction-rules AC-08: a ``block`` rule refuses only this item and
        # names the rule (the same per-entry shape bulk update uses).
        return _error_payload(
            index, artifact_id, RuleBlocked.code, str(exc), details=exc.details
        )
    if isinstance(exc, ValidationError):
        return _error_payload(index, artifact_id, "VALIDATION_ERROR", str(exc))
    return None


class BulkUpdateService(ServiceBase):
    """Transactional batch write across the types named in :data:`UPDATE_DISPATCH`."""

    @atomic_transaction
    def apply(
        self,
        workspace_id: UUID,
        entries: Sequence[BulkEntry],
        ctx: AuthContext,
    ) -> BulkUpdateResult:
        """Write every entry or nothing at all, except for rule refusals.

        An entry a ``block`` reaction rule refuses is left out and reported as
        ``RULE_BLOCKED``; the other entries are still written.

        Args:
            workspace_id: Workspace every entry must belong to. An entry naming an
                artifact of another workspace is refused (``WORKSPACE_MISMATCH``)
                rather than silently written: one request must not span two
                workspaces, or the RBAC gate it passed would not describe it.
            entries: 1..:data:`MAX_ENTRIES` :class:`BulkEntry` values.
            ctx: Resolved AuthContext of the caller.

        Returns:
            :class:`BulkUpdateResult`. ``updated`` carries the new versions of
            what was written; ``errors`` empty means that is every entry.

        Raises:
            ValidationError: The entry list is empty, longer than
                :data:`MAX_ENTRIES`, or not made of :class:`BulkEntry` values
                (400 at REST).
            PermissionDeniedError: The caller holds no write role in the target
                workspace (403; the API key may also be fenced elsewhere).
        """
        self._set_tenant_context(ctx)
        # The batch names ONE workspace, so authorise against the caller's
        # roles in it — ctx.active_roles is the tenant-wide union and an editor
        # of a sibling workspace must not write here (audit finding H-112).
        # Per-artifact item-level rules stay with the typed services (and
        # surface as a per-entry error).
        scoped_ctx = self._assert_workspace_write_rights(
            ctx, workspace_id, action="bulk update"
        )

        checked = self._validate_entries(entries)

        # Pre-flight: resolve every target before the first write. Structural
        # problems (unknown artifact, foreign workspace, type without a service,
        # a field name the service does not accept) are collected for the whole
        # batch, so the client learns about all of them at once instead of
        # one-per-round-trip.
        errors: list[dict[str, Any]] = []
        resolved: list[tuple[int, BulkEntry, str, UUID]] = []
        for index, entry in enumerate(checked):
            try:
                item_type, row_id = self._resolve_target(
                    index, entry, workspace_id, scoped_ctx
                )
            except _EntryRejected as rejected:
                errors.append(
                    _error_payload(
                        index,
                        entry.artifact_id,
                        rejected.code,
                        rejected.message,
                        field=rejected.field,
                    )
                )
                continue
            resolved.append((index, entry, item_type, row_id))

        if errors:
            # Nothing has been written yet; the batch is refused as a whole.
            return BulkUpdateResult(updated=(), errors=tuple(errors))

        seen_artifacts: set[str] = set()
        for index, entry, _item_type, _row_id in resolved:
            key = str(entry.artifact_id)
            if key in seen_artifacts:
                raise ValidationError(
                    f"entries[{index}] repeats artifact {entry.artifact_id}: "
                    "a row cannot be updated twice in one request"
                )
            seen_artifacts.add(key)

        services: dict[str, ServiceBase] = {}
        updated: list[Mapping[str, Any]] = []
        for index, entry, item_type, row_id in resolved:
            service = services.get(item_type)
            if service is None:
                service = _SERVICE_FACTORY[item_type]()
                services[item_type] = service
            try:
                item = UPDATE_DISPATCH[item_type](
                    service,
                    row_id,
                    scoped_ctx,
                    expected_version=entry.expected_version,
                    **entry.fields,
                )
            except RuleBlocked as exc:
                # The service's own savepoint has undone this entry; a rule
                # refuses only the item it is about (SPEC-reaction-rules 4.1).
                errors.append(_entry_error(index, entry, exc))
                continue
            except Exception as exc:  # noqa: BLE001 — classified by _entry_error
                # First failure aborts the batch: everything written so far (and
                # the failing call's own rolled-back savepoint) is discarded by
                # marking the outer transaction for rollback. No further query
                # runs after this point, which is what makes set_rollback safe.
                errors.append(_entry_error(index, entry, exc))
                transaction.set_rollback(True)
                return BulkUpdateResult(updated=(), errors=tuple(errors))
            updated.append(
                {"artifact_id": str(item.artifact_id), "version": item.version}
            )

        return BulkUpdateResult(updated=tuple(updated), errors=tuple(errors))

    # ------------------------------------------------------------------
    # Batch-level validation
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_entries(entries: Sequence[BulkEntry]) -> list[BulkEntry]:
        """Return the entries as a list, or raise the 400-class validation error."""
        if isinstance(entries, (str, bytes)) or not isinstance(entries, Sequence):
            raise ValidationError("entries must be a list of bulk entries")
        checked = list(entries)
        if not checked:
            raise ValidationError("entries must not be empty")
        if len(checked) > MAX_ENTRIES:
            raise ValidationError(
                f"entries must not contain more than {MAX_ENTRIES} items "
                f"(got {len(checked)})"
            )
        for position, entry in enumerate(checked):
            if not isinstance(entry, BulkEntry):
                raise ValidationError(
                    f"entries[{position}] is not a BulkEntry"
                )
        return checked

    # ------------------------------------------------------------------
    # Target resolution
    # ------------------------------------------------------------------

    def _resolve_target(
        self,
        index: int,
        entry: BulkEntry,
        workspace_id: UUID,
        ctx: AuthContext,
    ) -> tuple[str, UUID]:
        """Return ``(item_type, typed_row_id)`` for *entry*, or raise ``_EntryRejected``.

        Tenant isolation comes from the armed tenant context (``Artifact`` is a
        ``TenantScopedModel``); the workspace compare is explicit so a foreign
        workspace answers ``WORKSPACE_MISMATCH`` rather than a misleading 404.
        """
        artifact = (
            Artifact.objects.filter(id=entry.artifact_id, tenant_id=ctx.tenant_id)
            .only("id", "artifact_type", "workspace_id")
            .first()
        )
        if artifact is None:
            raise _EntryRejected(
                "NOT_FOUND", f"Artifact {entry.artifact_id} not found"
            )
        if artifact.workspace_id != workspace_id:
            raise _EntryRejected(
                "WORKSPACE_MISMATCH",
                f"Artifact {entry.artifact_id} does not belong to workspace "
                f"{workspace_id}",
            )

        item_type = artifact.artifact_type
        if item_type not in UPDATE_DISPATCH:
            raise _EntryRejected(
                "UNSUPPORTED_ARTIFACT_TYPE",
                f"Artifact type '{item_type}' does not support bulk update",
            )

        # A name the type's update method does not accept would otherwise raise
        # TypeError inside the service — a 500 for a client typo, and the exact
        # "silently wrong or crash" gap #851 closed on the REST side. Values are
        # still the service's business; only the names are checked here.
        unknown = sorted(set(entry.fields) - ACCEPTED_FIELDS[item_type])
        if unknown:
            raise _EntryRejected(
                "UNKNOWN_FIELD",
                f"'{item_type}' does not accept the field(s) "
                f"{', '.join(unknown)}",
                field=unknown[0],
            )

        row_id = (
            _ITEM_MODEL[item_type]
            .objects.filter(artifact_id=artifact.id, tenant_id=ctx.tenant_id)
            .values_list("id", flat=True)
            .first()
        )
        if row_id is None:
            # An artifact without its typed row is a data defect, not a caller
            # error — but it is still this entry that cannot be written.
            raise _EntryRejected(
                "NOT_FOUND",
                f"No {item_type} row backs artifact {entry.artifact_id}",
            )
        logger.debug(
            "bulk update: entry %s -> %s %s (workspace %s)",
            index,
            item_type,
            row_id,
            workspace_id,
        )
        return item_type, row_id


    # ------------------------------------------------------------------
    # Bulk workflow transition (Tabellenansicht slice 2)
    # ------------------------------------------------------------------

    def bulk_transition(
        self,
        ctx: AuthContext,
        item_type: str,
        artifact_ids: Sequence[UUID],
        to_state: str,
        change_reason: str,
    ) -> BulkTransitionResult:
        """Transition several artifacts of one type into one state.

        Partial success: each id runs through the normal workflow facade in its
        own savepoint, so one refused row neither aborts nor rolls back the
        others. The response names what moved and what was refused, by index.

        Args:
            ctx: Resolved AuthContext of the caller. ``active_roles`` is
                typically the tenant-wide union here (the request names no
                workspace), which is exactly why this method re-resolves the
                caller's roles **in the derived workspace** before writing.
            item_type: ``Artifact.artifact_type`` every id must have, e.g.
                ``"Requirement"``.
            artifact_ids: 1..:data:`MAX_TRANSITION_IDS` backing Artifact ids
                (the ids the table rows carry, not the typed row ids).
            to_state: Target state name as declared in the workspace's graph.
            change_reason: Non-empty reason, forwarded to every transition
                (the facade applies the workspace's change-reason policy).

        Returns:
            :class:`BulkTransitionResult`.

        Raises:
            ValidationError: Request defect (400): empty id list, more than
                :data:`MAX_TRANSITION_IDS` ids, a duplicate id, an unknown/blank
                ``item_type``/``to_state``, a blank ``change_reason``, or ids
                spanning two workspaces.
            PermissionDeniedError: The caller holds no write role in the
                workspace the ids belong to, or the API key is fenced elsewhere
                (403).
        """
        self._set_tenant_context(ctx)

        clean_type = self._validate_transition_request(
            item_type, artifact_ids, to_state, change_reason
        )
        ids = [UUID(str(value)) for value in artifact_ids]

        # One lookup for the whole batch: what exists, of which type, in which
        # workspace. Missing ids are per-row NOT_FOUND (never a batch defect —
        # a deleted row must not block the rows the user selected with it).
        rows = {
            row["id"]: row
            for row in Artifact.objects.filter(
                id__in=ids, tenant_id=ctx.tenant_id
            ).values("id", "artifact_type", "workspace_id")
        }
        workspace_id = self._derive_transition_workspace(ids, rows)
        if workspace_id is None:
            # Nothing resolved: no workspace to check, and every id is a
            # NOT_FOUND row. Report that instead of inventing a 403.
            return BulkTransitionResult(
                transitioned=(),
                failed=tuple(
                    self._transition_not_found(index, artifact_id)
                    for index, artifact_id in enumerate(ids)
                ),
            )

        scoped_ctx = self._assert_workspace_write_rights(
            ctx, workspace_id, action="bulk transition"
        )

        transitioned: list[Mapping[str, Any]] = []
        failed: list[Mapping[str, Any]] = []
        for index, artifact_id in enumerate(ids):
            row = rows.get(artifact_id)
            if row is None:
                failed.append(self._transition_not_found(index, artifact_id))
                continue
            if row["artifact_type"] != clean_type:
                failed.append(
                    _error_payload(
                        index,
                        artifact_id,
                        "VALIDATION_ERROR",
                        f"Artifact {artifact_id} is a '{row['artifact_type']}', "
                        f"not a '{clean_type}'",
                    )
                )
                continue

            try:
                state = self._transition_one(
                    scoped_ctx, clean_type, artifact_id, to_state, change_reason
                )
            except Exception as exc:  # classified by _transition_error
                failure = _transition_error(index, artifact_id, exc)
                if failure is None:
                    raise
                failed.append(failure)
                continue
            transitioned.append(
                {"artifact_id": str(artifact_id), "state": state}
            )

        return BulkTransitionResult(
            transitioned=tuple(transitioned), failed=tuple(failed)
        )

    @staticmethod
    def _validate_transition_request(
        item_type: str,
        artifact_ids: Sequence[UUID],
        to_state: str,
        change_reason: str,
    ) -> str:
        """Return the normalised item type, or raise the 400-class defect."""
        if isinstance(artifact_ids, (str, bytes)) or not isinstance(
            artifact_ids, Sequence
        ):
            raise ValidationError("ids must be a list of artifact ids")
        ids = list(artifact_ids)
        if not ids:
            raise ValidationError("ids must not be empty")
        if len(ids) > MAX_TRANSITION_IDS:
            raise ValidationError(
                f"ids must not contain more than {MAX_TRANSITION_IDS} items "
                f"(got {len(ids)})"
            )
        seen: set[str] = set()
        for position, value in enumerate(ids):
            if not isinstance(value, UUID):
                raise ValidationError(f"ids[{position}] is not a UUID")
            if str(value) in seen:
                raise ValidationError(
                    f"ids[{position}] repeats artifact {value}: a row cannot be "
                    "transitioned twice in one request"
                )
            seen.add(str(value))
        clean_type = (item_type or "").strip()
        if not clean_type:
            raise ValidationError("item_type must not be empty")
        if clean_type not in ARTIFACT_TYPE_MODELS:
            raise ValidationError(
                f"'{clean_type}' is not an artifact type that can be transitioned"
            )
        if not (to_state or "").strip():
            raise ValidationError("to_state must not be empty")
        if not (change_reason or "").strip():
            raise ValidationError("change_reason must not be empty")
        return clean_type

    @staticmethod
    def _derive_transition_workspace(
        ids: Sequence[UUID], rows: Mapping[UUID, Mapping[str, Any]]
    ) -> UUID | None:
        """Return the one workspace the resolvable ids belong to.

        ``None`` when no id resolved. Raises ``ValidationError`` naming the first
        id whose workspace differs: one request must not span two workspaces, or
        the role fence it passed would not describe it.
        """
        workspace_id: UUID | None = None
        for artifact_id in ids:
            row = rows.get(artifact_id)
            if row is None:
                continue
            if workspace_id is None:
                workspace_id = row["workspace_id"]
            elif row["workspace_id"] != workspace_id:
                raise ValidationError(
                    f"Artifact {artifact_id} belongs to another workspace: one "
                    "bulk transition must stay inside a single workspace"
                )
        return workspace_id

    def _assert_workspace_write_rights(
        self, ctx: AuthContext, workspace_id: UUID, *, action: str
    ) -> AuthContext:
        """Authorise the caller in *workspace_id* and scope *ctx* to it.

        Returns a context whose ``active_roles`` are the roles held **in that
        workspace** and whose ``workspace_id`` names it. That single change is
        what makes the downstream gates (the workflow facade's preset
        transition roles, signature gate and the typed services' own
        permission checks) evaluate the right authority: they read
        ``ctx.active_roles``. Shared by :meth:`apply` and
        :meth:`bulk_transition` so both batch shapes authorise identically
        (audit findings H-112).

        Raises:
            PermissionDeniedError: The key is fenced away from the workspace, or
                the caller holds no role there that permits a write (403).
        """
        from auth_tenancy.resource_scope import workspace_fence_denial
        from auth_tenancy.services.authorization import (
            AuthorizationService,
            Operation,
        )

        fence = tuple(getattr(ctx, "api_key_workspace_ids", ()) or ())
        denial = workspace_fence_denial(fence, workspace_id)
        if denial is not None:
            raise PermissionDeniedError(denial)

        authz = AuthorizationService()
        roles = authz.active_roles_for(
            user_id=ctx.user_id, workspace_id=workspace_id
        )
        if not authz.decide_access(roles, Operation.WRITE).allow:
            raise PermissionDeniedError(
                f"Permission denied: {action} requires a write role in "
                f"workspace {workspace_id}, user has {roles}"
            )
        return dataclasses.replace(
            ctx, active_roles=roles, workspace_id=workspace_id
        )

    def _transition_one(
        self,
        ctx: AuthContext,
        item_type: str,
        artifact_id: UUID,
        to_state: str,
        change_reason: str,
    ) -> str:
        """Run one id through its owning transition path; return the new state.

        The typed-row translation and the Document-vs-facade dispatch live in
        :class:`application.artifact_lifecycle_service.ArtifactLifecycleService`
        (issue #2233), the same seam the single-artifact MCP tool uses. Sharing
        it is what keeps the batch and single paths from diverging on the
        F-1/F-5 Document side effects (issue #1981).

        No ETag is published by this endpoint, so there is no caller revision to
        compare: ``expected_version=None`` keeps the batch's last-writer-wins
        behaviour while the freeze logic still runs.

        Raises:
            NotFoundError: The artifact has no typed row (data defect).
            Plus every refusal the owning transition path raises.
        """
        from application.artifact_lifecycle_service import ArtifactLifecycleService

        service = ArtifactLifecycleService()
        target = service.resolve(artifact_id, ctx, item_type=item_type)
        return service.apply_transition(
            target,
            to_state,
            ctx,
            change_reason=change_reason,
            expected_version=None,
        )

    @staticmethod
    def _transition_not_found(
        index: int, artifact_id: UUID
    ) -> Mapping[str, Any]:
        """The per-row payload for an id that does not resolve in this tenant."""
        return _error_payload(
            index, artifact_id, "NOT_FOUND", f"Artifact {artifact_id} not found"
        )


__all__ = [
    "ACCEPTED_FIELDS",
    "MAX_ENTRIES",
    "MAX_TRANSITION_IDS",
    "UPDATE_DISPATCH",
    "BulkEntry",
    "BulkTransitionResult",
    "BulkUpdateResult",
    "BulkUpdateService",
]
