"""Adapter registry: multi-artifact interview formalize() -> real create_X() calls.

Every entry MUST call the existing, production ``create_X()`` service method
for that type -- never a shortcut insert path. This is what keeps workflow
state initialization (e.g. RequirementService.create_requirement() calling
initialize_workflow_states() internally) correct for free.

Contract (Task 3): ``CreatedArtifactRef.artifact_id`` is ALWAYS the
``persistence.Artifact`` PK -- the FK target of both
``InterviewSessionArtifact.artifact`` and ``TraceLink`` endpoints. Subtype
rows (Requirement, StakeholderNeed, Risk, ...) carry their own row id next to
the artifact FK, so adapters normalize ``obj.artifact_id``/``dto.artifact_id``
rather than the subtype id. The registry covers all 9 in-scope types,
including GlossaryTerm: Datenmodell-Konsolidierung Phase 3 gave GlossaryTerm
a backing Artifact row (see ``persistence.artifact_backing.ensure_artifact``
and ``GlossaryService.create``), closing the gap that used to make this
adapter reject every proposal with a ValidationError.
"""
from __future__ import annotations

import inspect
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from application.adr_service import AdrService
from application.architecture_service import ArchitectureService
from application.base import ValidationError
from application.glossary_service import GlossaryService
from application.goal_service import GoalService
from application.issue_service import IssueService
from application.requirement_service import RequirementService
from application.risk_service import RiskService
from application.stakeholder_need_service import StakeholderNeedService
from application.test_service import TestService
from auth_tenancy.context import AuthContext
from persistence.models import GlossaryTerm
from application.reaction_rules.writes import (
    attribute_values,
    note_write,
    rule_write,
)

logger = logging.getLogger(__name__)

# #2044: reserved key the SINGLE-mode formalize path uses to carry the
# human-answer provenance of a TestCase to this adapter. It is never a protocol
# field or a create_X() kwarg: _test_case strips it before delegating, and the
# multi/proposal validation allowlist rejects unknown keys so a client cannot
# set it there. Multi-mode therefore keeps the ai_generated/unreviewed default.
TEST_ORIGIN_FIELD = "__interview_test_origin"


@dataclass(frozen=True)
class CreatedArtifactRef:
    # Always the persistence.Artifact PK -- see module docstring contract.
    # Consumed by InterviewSessionArtifact.artifact and both TraceLink endpoints.
    artifact_id: UUID
    artifact_type: str
    # The user-facing subtype row id (Requirement.id, Goal version-row id, ...).
    # Distinct UUID from artifact_id. This is what formalize() reports in
    # resulting_artifact_ids (issue #736): the id requirement.get()/
    # RequirementService.get_requirement() resolve.
    entity_id: UUID


def _requirement(fields: dict, ctx: AuthContext, workspace_id) -> CreatedArtifactRef:
    obj = RequirementService().create_requirement(workspace_id=workspace_id, ctx=ctx, **fields)
    return CreatedArtifactRef(
        artifact_id=obj.artifact_id, artifact_type="Requirement", entity_id=obj.id
    )


def _change_request(fields: dict, ctx: AuthContext, workspace_id) -> CreatedArtifactRef:
    """Create a ChangeRequest from a proposal (#2474).

    A change statement ("we changed our mind about …", a CAPA instruction)
    belongs in a CCB record with a change reason, not in a silently rewritten
    artifact. ``create_change_request`` is the production create path REST/MCP
    use, so workflow state, uid allocation and audit come for free.
    """
    # Local import: a module-level one closes an import cycle
    # (ChangeRequestService -> ... -> this adapter registry).
    from application.change_request_service import ChangeRequestService

    obj = ChangeRequestService().create_change_request(
        workspace_id=workspace_id, ctx=ctx, **fields
    )
    return CreatedArtifactRef(
        artifact_id=obj.artifact_id, artifact_type="ChangeRequest", entity_id=obj.id
    )


def _test_plan(fields: dict, ctx: AuthContext, workspace_id) -> CreatedArtifactRef:
    """Create a TestPlan from a proposal (#2483).

    CI/acceptance statements ("an E2E run gates the release") are a test
    strategy, not a single test case. ``create_test_plan`` is the production
    create path REST/MCP use.
    """
    from application.test_plan_service import TestPlanService

    obj = TestPlanService().create_test_plan(
        workspace_id=workspace_id, ctx=ctx, **fields
    )
    return CreatedArtifactRef(
        artifact_id=obj.artifact_id, artifact_type="TestPlan", entity_id=obj.id
    )


def _main_goal(fields: dict, ctx: AuthContext, workspace_id) -> CreatedArtifactRef:
    """Create a MainGoal from a proposal (D2).

    ``create_manual`` returns a plain dict without the backing Artifact id, so
    the row is re-read once -- the artifact id is what the accept path links
    against.
    """
    from application.main_goal_service import MainGoalService
    from application.models import MainGoal

    created = MainGoalService().create_manual(
        workspace_id=workspace_id, ctx=ctx, **fields
    )
    row = MainGoal.objects.get(id=created["id"])
    return CreatedArtifactRef(
        artifact_id=row.artifact_id, artifact_type="MainGoal", entity_id=row.id
    )


def _document(fields: dict, ctx: AuthContext, workspace_id) -> CreatedArtifactRef:
    """Create a Document from a proposal (D3).

    ``kind`` is a required field of ``create_document`` -- the extraction prompt
    has to supply one (the service rejects an unknown or missing kind).
    """
    from application.document_service import DocumentService

    obj = DocumentService().create_document(workspace_id, ctx, **fields)
    return CreatedArtifactRef(
        artifact_id=obj.artifact_id, artifact_type="Document", entity_id=obj.id
    )


def _one(candidates: list, what: str, value: Any) -> Any:
    """Return the single candidate or raise a caller-visible validation error."""
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise ValidationError(f"{what} {value!r} was not found in this workspace")
    names = ", ".join(sorted(str(getattr(c, "title", getattr(c, "name", ""))) for c in candidates))
    raise ValidationError(
        f"{what} {value!r} is ambiguous ({len(candidates)} matches: {names}); "
        "use the id instead"
    )


def resolve_icd_fields(fields: dict, ctx: AuthContext, workspace_id) -> dict:
    """Resolve an Icd proposal's endpoints to ids (D4).

    Accepts ``source_element_id``/``target_element_id`` or the human
    ``source_element_title``/``target_element_title``. Runs both at capture time
    (an unresolvable proposal is dropped before it reaches the inbox) and at
    accept time (idempotent: already-resolved ids are re-verified, not
    re-guessed). Returns a JSON-safe dict: ids as strings, title keys removed,
    ``name`` defaulted from the endpoints.
    """
    architecture = ArchitectureService()
    data = dict(fields)
    source_title = data.pop("source_element_title", None)
    target_title = data.pop("target_element_title", None)
    source_raw = data.pop("source_element_id", None)
    target_raw = data.pop("target_element_id", None)

    def endpoint(raw: Any, title: Any, side: str) -> uuid.UUID:
        if title:
            # Server-side pre-filter (`search` is icontains over title/
            # description/uid), then an exact, case-insensitive match -- never
            # the whole workspace materialised just to resolve one name.
            candidates = architecture.list_architecture_elements(
                workspace_id, ctx, search=str(title)
            )
            matches = [
                el for el in candidates
                if str(el.title).strip().casefold() == str(title).strip().casefold()
            ]
            return _one(matches, f"{side} architecture element", title).id
        try:
            element_id = uuid.UUID(str(raw))
        except (AttributeError, TypeError, ValueError):
            raise ValidationError(
                f"Icd needs a resolvable {side}: pass source_element_id/"
                "target_element_id or source_element_title/target_element_title"
            ) from None
        # A model-supplied id is untrusted too: it must exist in this workspace.
        architecture.get_architecture_element(element_id, ctx)
        return element_id

    source_id = endpoint(source_raw, source_title, "source")
    target_id = endpoint(target_raw, target_title, "target")
    if source_id == target_id:
        raise ValidationError("Icd source and target must be different elements")

    data["source_element_id"] = str(source_id)
    data["target_element_id"] = str(target_id)
    if not str(data.get("name") or "").strip():
        data["name"] = f"{source_title or source_id} -> {target_title or target_id}"
    return data


def _icd(fields: dict, ctx: AuthContext, workspace_id) -> CreatedArtifactRef:
    """Create an Icd from a proposal (D4).

    Endpoint resolution lives in :func:`resolve_icd_fields` (shared with the
    capture-time validation); a proposal that cannot name two real elements is
    refused with a clear message instead of linking a wrong pair.
    """
    from icd.icd_manager import IcdCreateDTO
    from icd.services import create_icd

    data = resolve_icd_fields(fields, ctx, workspace_id)
    result = create_icd(
        IcdCreateDTO(
            ctx=ctx,
            tenant_id=ctx.tenant_id,
            workspace_id=workspace_id,
            source_element_id=uuid.UUID(data.pop("source_element_id")),
            target_element_id=uuid.UUID(data.pop("target_element_id")),
            created_by_id=str(ctx.user_id) if ctx.user_id else None,
            **data,
        )
    )
    return CreatedArtifactRef(
        artifact_id=result.icd.artifact_id, artifact_type="Icd", entity_id=result.icd.id
    )


def resolve_work_item_fields(fields: dict, ctx: AuthContext, workspace_id) -> dict:
    """Resolve a WorkItem proposal's owning document to its id (D5).

    ``document_id`` may be given directly, or ``document_title`` is matched
    against the workspace's documents. Shared by capture-time validation and the
    accept adapter; returns a JSON-safe dict with the title key removed.
    """
    from application.document_service import DocumentService

    data = dict(fields)
    document_id = data.pop("document_id", None)
    document_title = data.pop("document_title", None)
    if document_id:
        DocumentService().get_document(uuid.UUID(str(document_id)), ctx)
        data["document_id"] = str(document_id)
        return data
    if not document_title:
        raise ValidationError(
            "WorkItem needs its owning document: pass document_id or document_title"
        )
    documents = DocumentService().list_documents(workspace_id, ctx)
    matches = [
        doc for doc in documents
        if str(doc.title).strip().casefold() == str(document_title).strip().casefold()
    ]
    data["document_id"] = str(_one(matches, "document", document_title).id)
    return data


def _work_item(fields: dict, ctx: AuthContext, workspace_id) -> CreatedArtifactRef:
    """Create a WorkItem from a proposal (D5).

    A work item always lives inside a document; :func:`resolve_work_item_fields`
    finds it (or refuses), so no orphan item is created.
    """
    from application.work_item_service import WorkItemService

    data = resolve_work_item_fields(fields, ctx, workspace_id)
    document_id = uuid.UUID(data.pop("document_id"))
    obj = WorkItemService().create_work_item(
        workspace_id, document_id, ctx, **data
    )
    return CreatedArtifactRef(
        artifact_id=obj.artifact_id, artifact_type="WorkItem", entity_id=obj.id
    )


@rule_write()
def _stakeholder_need(fields: dict, ctx: AuthContext, workspace_id) -> CreatedArtifactRef:
    """Create a StakeholderNeed, persisting its Artifact carrier field.

    ADR-006 / #2457: ``stakeholder`` is an ISO-42010 classification stored on
    the backing ``Artifact`` (a LIST, which ``custom_fields`` cannot carry), not
    a kwarg of ``StakeholderNeedService.create``. It is split off here and
    written through the same gateway REST/MCP use, so the capture proposal can
    actually set it instead of having it rejected as an unknown field.
    """
    adapter_fields = dict(fields)
    stakeholder = adapter_fields.pop("stakeholder", None)
    dto = StakeholderNeedService().create(
        ctx=ctx, workspace_id=workspace_id, **adapter_fields
    )
    if stakeholder:
        from application.artifact_attribute_gateway import (
            ArtifactAttributeGateway,
            AttributeValues,
        )
        from application.attribute_definition_service import (
            AttributeDefinitionNotFound,
        )

        before = attribute_values(dto, ["stakeholder"])
        try:
            ArtifactAttributeGateway().write(
                ctx,
                "StakeholderNeed",
                dto,
                AttributeValues(core={"stakeholder": list(stakeholder)}),
            )
        except AttributeDefinitionNotFound:
            # A workspace without a bootstrapped definition cannot validate the
            # option list; the create above stays successful (same no-op rule
            # as mcp_server.tools.system_fields.apply_system_fields).
            logger.debug(
                "stakeholder not persisted for need %s: no attribute definition",
                dto.id,
            )
        note_write(ctx, dto, "StakeholderNeed", before, ["stakeholder"])
    return CreatedArtifactRef(
        artifact_id=dto.artifact_id, artifact_type="StakeholderNeed", entity_id=dto.id
    )


def _architecture_element(fields: dict, ctx: AuthContext, workspace_id) -> CreatedArtifactRef:
    # ArchitectureService.create_architecture_element takes `title`, NOT
    # `name` -- forwarded generically via **fields, so callers (build_adapter_fields
    # / a multi-mode proposal) must supply `title`; anything else raises
    # TypeError, which both formalize paths convert into a ValidationError.
    adapter_fields = dict(fields)
    parent = adapter_fields.get("parent_id")
    if parent is None or (isinstance(parent, str) and not parent.strip()):
        # #2043: the interview asks parent_id as free text and it is OPTIONAL.
        # A blank answer means "no parent" -> a root; drop the kwarg so the
        # service's own default (None) is used. Invariant I5 then allows the
        # root only when the workspace has none, and rejects a second one.
        # Never invent a parent or bypass the service's validator here.
        adapter_fields.pop("parent_id", None)
    elif not isinstance(parent, UUID):
        # The protocol degrades the FK reference to free text; normalise it to
        # a UUID so a malformed id fails here with a readable ValidationError
        # instead of a DB-level coercion error. Existence / cross-workspace
        # (I3), cycle (I1) and single-root (I5) checks stay in the service.
        try:
            adapter_fields["parent_id"] = UUID(str(parent).strip())
        except (ValueError, AttributeError, TypeError) as exc:
            raise ValidationError(
                f"parent_id must be the id of an existing ArchitectureElement, "
                f"got {parent!r}."
            ) from exc
    try:
        obj = ArchitectureService().create_architecture_element(
            workspace_id=workspace_id, ctx=ctx, **adapter_fields
        )
    except ValidationError as exc:
        # #2043: make an I5 rejection actionable in an interview -- the host
        # can re-ask the parent_id question instead of looping on a "second
        # root" error the user has no way to resolve.
        if "[I5]" in str(exc) and "parent_id" not in adapter_fields:
            raise ValidationError(
                f"{exc} Answer the 'parent_id' interview question with the id "
                "of an existing ArchitectureElement to attach this element "
                "under it."
            ) from exc
        raise
    return CreatedArtifactRef(
        artifact_id=obj.artifact_id, artifact_type="ArchitectureElement", entity_id=obj.id
    )


def _risk(fields: dict, ctx: AuthContext, workspace_id) -> CreatedArtifactRef:
    # probability/impact are required, no default, on RiskService.create_risk --
    # a KeyError here on a malformed proposal has NO per-item catch: it
    # propagates unchanged out of InterviewService._formalize_multi()'s
    # transaction.atomic(), rolling back the ENTIRE batch (the service layer
    # converts it to a ValidationError at the batch boundary -- Task 3).
    obj = RiskService().create_risk(
        workspace_id=workspace_id,
        title=fields["title"],
        probability=fields["probability"],
        impact=fields["impact"],
        ctx=ctx,
        **{k: v for k, v in fields.items() if k not in ("title", "probability", "impact")},
    )
    return CreatedArtifactRef(artifact_id=obj.artifact_id, artifact_type="Risk", entity_id=obj.id)


def _test_case(fields: dict, ctx: AuthContext, workspace_id) -> CreatedArtifactRef:
    # #424 / #2044: provenance follows the interview's actual producer.
    # * Single mode (human answered every protocol field): the caller sets
    #   TEST_ORIGIN_FIELD="manual" -> origin=manual, reviewed=True.
    # * Multi/proposal mode (LLM extracted a fenced JSON proposal, no
    #   per-TestCase human confirmation gate): the key is absent -> the
    #   ai_generated/unreviewed default stays, so prompt output never counts
    #   as verified evidence (the false-green class #424 closes).
    #
    # Overwrite protection: a tenant-defined interview protocol derives its
    # field names from attribute definitions, so a field literally named
    # ``origin``/``reviewed`` (or our reserved key) can land in *fields*.
    # Keyword-argument ordering provides no protection here —
    # ``create_test_case(..., origin=X, **fields)`` raises ``TypeError: got
    # multiple values for keyword argument 'origin'`` regardless of order.
    # The normative mechanism is therefore this dictionary filter: the adapter
    # owns ``origin``/``reviewed``, every other proposal field (including
    # ``scenario_kind``) passes through.
    origin = fields.get(TEST_ORIGIN_FIELD, "ai_generated")
    adapter_fields = {
        key: value
        for key, value in fields.items()
        if key not in ("origin", "reviewed", TEST_ORIGIN_FIELD)
    }
    obj = TestService().create_test_case(
        workspace_id=workspace_id,
        ctx=ctx,
        origin=origin,
        reviewed=origin == "manual",
        **adapter_fields,
    )
    return CreatedArtifactRef(
        artifact_id=obj.artifact_id, artifact_type="TestCase", entity_id=obj.id
    )


def _adr(fields: dict, ctx: AuthContext, workspace_id) -> CreatedArtifactRef:
    # description is required (no default) on AdrService.create_adr.
    obj = AdrService().create_adr(
        workspace_id=workspace_id,
        title=fields["title"],
        description=fields["description"],
        ctx=ctx,
        **{k: v for k, v in fields.items() if k not in ("title", "description")},
    )
    return CreatedArtifactRef(artifact_id=obj.artifact_id, artifact_type="Adr", entity_id=obj.id)


def _issue(fields: dict, ctx: AuthContext, workspace_id) -> CreatedArtifactRef:
    obj = IssueService().create_issue(workspace_id=workspace_id, ctx=ctx, **fields)
    return CreatedArtifactRef(
        artifact_id=obj.artifact_id, artifact_type="Issue", entity_id=obj.id
    )


def _goal(fields: dict, ctx: AuthContext, workspace_id) -> CreatedArtifactRef:
    # keyword-only args, returns a dict, and raises PermissionDeniedError if
    # Workspace.goals_enabled is False -- that exception propagates unchanged
    # through _formalize_multi()'s transaction (Task 3), rolling everything back.
    result = GoalService().create_version(workspace_id=workspace_id, ctx=ctx, **fields)
    return CreatedArtifactRef(
        artifact_id=result["artifact_id"], artifact_type="Goal", entity_id=result["id"]
    )


def _glossary_term(fields: dict, ctx: AuthContext, workspace_id) -> CreatedArtifactRef:
    # Datenmodell-Konsolidierung Phase 3 (PR #880): GlossaryTerm gained a
    # backing Artifact row, so the historical refusal no longer applies --
    # this plan's own Global Constraints/V11 assumed this was still blocked;
    # verified resolved against the current tree before this task ran.
    dto = GlossaryService().create(
        ctx=ctx,
        workspace_id=workspace_id,
        # `term`, not `title`: GlossaryTerm is not in IN_SCOPE_ARTIFACT_TYPES,
        # so start() rejects it and no title-based single-kind protocol can
        # reach this adapter. The only caller is a hand-built multi-mode
        # confirmed_proposal, which names the create_X() kwargs directly (the
        # factory-default multi prompt does not propose GlossaryTerm at all).
        # A missing key raises KeyError, which _formalize_multi converts into
        # a ValidationError.
        term=fields["term"],
        definition=fields.get("definition", ""),
        synonyms=fields.get("synonyms"),
        abbreviation=fields.get("abbreviation", ""),
    )
    # GlossaryTermDTO (unlike the sibling DTOs/ORM objects above) does not
    # expose artifact_id -- look it up directly. ensure_artifact() already
    # populated the FK inside GlossaryService.create()'s own transaction.
    artifact_id = GlossaryTerm.objects.values_list("artifact_id", flat=True).get(pk=dto.id)
    return CreatedArtifactRef(
        artifact_id=artifact_id, artifact_type="GlossaryTerm", entity_id=dto.id
    )


# Protocol field name -> create_X() kwarg name. The factory-default interview
# protocol (interview_protocol._default_protocol_yaml) elicits `title` and
# `rationale` for every in-scope type, but `rationale` is a kwarg on none of
# the create_X() signatures -- every service calls that field `description`.
# _formalize_single used to do this rename inline for Requirement only; it
# lives here so all 8 types share exactly one mapping.
_PROTOCOL_FIELD_ALIASES = {"rationale": "description"}


def build_adapter_fields(collected_fields: dict) -> dict:
    """Translate an interview session's ``collected_fields`` into adapter kwargs.

    Applies :data:`_PROTOCOL_FIELD_ALIASES` and forwards everything else
    untouched. An explicitly collected target name always wins over an alias
    (a protocol that declares ``description`` directly is authoritative) — but
    the alias *source* is never dropped (review finding R-B1-1): if both are
    collected, ``rationale`` stays a separate key. ``Requirement`` accepts
    ``description=`` and ``rationale=`` side by side; for every other type the
    surviving alias key surfaces as a ``TypeError`` from the ``create_X()``
    signature, which both formalize paths convert into a ``ValidationError``
    naming the field. Silently discarding an answered question is the one
    outcome that must not happen.

    Unknown keys are deliberately **not** filtered: a workspace-custom
    protocol chooses its own field names, so a key the target ``create_X()``
    does not accept must surface as a ``TypeError`` -- which both
    ``_formalize_single`` and ``_formalize_multi`` convert into a clean
    ``ValidationError`` naming the offending field -- rather than being
    silently dropped, which would create an artifact missing the answer the
    user actually gave.

    Args:
        collected_fields: ``InterviewSession.collected_fields``.

    Returns:
        A new dict; the input is never mutated.
    """
    fields = dict(collected_fields)
    for source, target in _PROTOCOL_FIELD_ALIASES.items():
        if source not in fields:
            continue
        # `or ""` mirrors every create_X() default: description is NOT NULL,
        # so an unanswered optional field must become "" and never None.
        value = fields.pop(source) or ""
        if target in fields:
            # Both collected: the explicit target name wins, and the alias
            # source survives as its own key instead of being dropped (R-B1-1).
            fields[source] = value
        else:
            fields[target] = value
    return fields


ARTIFACT_CREATION_ADAPTERS: dict[str, Callable[[dict, AuthContext, Any], CreatedArtifactRef]] = {
    "Requirement": _requirement,
    "StakeholderNeed": _stakeholder_need,
    "ArchitectureElement": _architecture_element,
    "Risk": _risk,
    "TestCase": _test_case,
    "Adr": _adr,
    "Issue": _issue,
    "Goal": _goal,
    "GlossaryTerm": _glossary_term,
    # #2474: a change statement becomes a CCB record instead of a silently
    # rewritten (or duplicated) artifact.
    "ChangeRequest": _change_request,
    # #2483: CI/acceptance statements are a test strategy, not one test case.
    "TestPlan": _test_plan,
    # D2/D3: the remaining content types with a production create path.
    "MainGoal": _main_goal,
    "Document": _document,
    # D4/D5: endpoint/document resolution happens inside the adapter.
    "Icd": _icd,
    "WorkItem": _work_item,
}


# The production create_X() each adapter delegates to. Single source of truth
# for the interview WRITE allowlist: InterviewService.formalize() derives the
# permitted proposal field names from these signatures instead of hardcoding a
# parallel list that would drift the moment a create_X() gains a field.
_CREATE_METHODS: dict[str, Callable[..., Any]] = {
    "Requirement": RequirementService.create_requirement,
    "StakeholderNeed": StakeholderNeedService.create,
    "ArchitectureElement": ArchitectureService.create_architecture_element,
    "Risk": RiskService.create_risk,
    "TestCase": TestService.create_test_case,
    "Adr": AdrService.create_adr,
    "Issue": IssueService.create_issue,
    "Goal": GoalService.create_version,
    "GlossaryTerm": GlossaryService.create,
}

# Infrastructure parameters, never artifact data a model/caller supplies.
_CREATE_INTERNAL_PARAMS: frozenset[str] = frozenset({"self", "ctx", "workspace_id"})


def _signature_field_names(method: Callable[..., Any]) -> frozenset[str]:
    """Writable kwargs of one create_X(), excluding infrastructure params."""
    return frozenset(
        name
        for name in inspect.signature(method).parameters
        if name not in _CREATE_INTERNAL_PARAMS
    )


# Computed once at import so validation stays stable even if a test patches a
# create_X() with a Mock (a patched MagicMock's signature is `(*args, **kwargs)`
# and would otherwise collapse the allowlist to nothing).
#: Artifact-level carrier fields a create adapter persists itself (through the
#: shared attribute gateway), beyond the create_X() kwargs. ADR-006: these are
#: classifications on the backing ``Artifact`` because they are lists or
#: multi-value relations the type service does not own. #2457 added
#: ``StakeholderNeed.stakeholder``; Adr.deciders / Issue.assignee stay out until
#: their adapters persist them too -- advertising them without a writer would
#: only move the failure from the allowlist into the adapter.
_CARRIER_EXTRA_FIELDS: dict[str, frozenset[str]] = {
    "StakeholderNeed": frozenset({"stakeholder"}),
}

_ALLOWED_FIELDS_BY_TYPE: dict[str, frozenset[str]] = {
    artifact_type: _signature_field_names(method)
    | _CARRIER_EXTRA_FIELDS.get(artifact_type, frozenset())
    for artifact_type, method in _CREATE_METHODS.items()
}


def allowed_fields_for(artifact_type: str) -> frozenset[str]:
    """Return the derived writable field names for *artifact_type*.

    Derived from the live create_X() signature (the single write contract every
    create transport uses), not a hardcoded field list. Tenant-defined custom
    attributes are added on top by ``InterviewService`` from the resolved
    attribute definition. An unknown type has no allowlist here.

    ``ChangeRequest`` is resolved lazily (#2474): importing its service at
    module level closes an application import cycle, so it stays out of
    ``_CREATE_METHODS`` and is derived on demand instead.
    """
    if artifact_type == "ChangeRequest":
        from application.change_request_service import ChangeRequestService

        return _signature_field_names(ChangeRequestService.create_change_request)
    if artifact_type == "TestPlan":
        from application.test_plan_service import TestPlanService

        return _signature_field_names(TestPlanService.create_test_plan)
    if artifact_type == "MainGoal":
        from application.main_goal_service import MainGoalService

        return _signature_field_names(MainGoalService.create_manual)
    if artifact_type == "Document":
        from application.document_service import DocumentService

        return _signature_field_names(DocumentService.create_document)
    if artifact_type == "WorkItem":
        from application.work_item_service import WorkItemService

        return _signature_field_names(WorkItemService.create_work_item) | {
            "document_title"
        }
    if artifact_type == "Icd":
        # No DRF serializer on the ICD path; this is the create contract plus
        # the two title fields the adapter resolves.
        return frozenset(
            {
                "name", "direction", "interface_type", "semantic_description",
                "preconditions", "postconditions", "invariants", "custom_fields",
                "source_element_id", "target_element_id",
                "source_element_title", "target_element_title",
            }
        )
    return _ALLOWED_FIELDS_BY_TYPE.get(artifact_type, frozenset())
