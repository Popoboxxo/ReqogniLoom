"""OpenAPI response serializers for write actions (SPEC-reaction-rules 6.4).

Reaction-rule warnings are an **additive, write-only** top-level key next to
the unchanged entity fields. The entity serializers stay untouched (no GET ever
publishes it); every write action documents its own dedicated response
serializer class that adds the optional ``warnings`` list. Runtime injection
lives in ``rest_api.views_common.BaseEntityViewSet.finalize_response``; these
classes only describe the shape.
"""
from __future__ import annotations

from typing import Any

from rest_framework import serializers

from rest_api.serializers_entity import RequirementSerializer

#: New classes, cached by their unique component name (drf-spectacular reads
#: ``__name__`` and warns on collisions).
_CACHE: dict[str, type[serializers.Serializer]] = {}


class RuleWarningSerializer(serializers.Serializer):
    """One reaction-rule warning (SPEC-reaction-rules 6.4 ``RuleWarning``)."""

    code = serializers.CharField(
        help_text="Machine-readable warning code, e.g. ``RULE_WARNING``."
    )
    detail = serializers.CharField(help_text="Human-readable warning text.")
    rule = serializers.CharField(
        required=False,
        allow_null=True,
        help_text="Name of the rule that produced the warning, or null.",
    )


def write_response_serializer(
    name: str, base_serializer: type[serializers.Serializer]
) -> type[serializers.Serializer]:
    """A dedicated write-action response serializer: *base* + ``warnings``.

    The base entity serializer is never modified; the subclass is used only in
    ``@extend_schema(responses=...)`` for the write action.
    """
    cached = _CACHE.get(name)
    if cached is not None:
        return cached
    cls = type(
        name,
        (base_serializer,),
        {
            "__module__": __name__,
            "__doc__": (
                f"{base_serializer.__name__} plus the additive top-level "
                "``warnings`` key of a write response."
            ),
            "warnings": RuleWarningSerializer(many=True, required=False),
        },
    )
    _CACHE[name] = cls
    return cls


def transition_response_serializer(
    name: str,
    *,
    entity_serializer: type[serializers.Serializer] | None = None,
    entity_key: str | None = None,
) -> type[serializers.Serializer]:
    """Response serializer for ``POST .../transitions/`` / ``.../reactivate/``.

    Every ViewSet's transition envelope carries ``id``, ``previous_state``,
    ``new_state`` and (where applicable) the workflow ``version``; sets that
    embed the refreshed entity spread it under *entity_key*.
    """
    cached = _CACHE.get(name)
    if cached is not None:
        return cached
    fields: dict[str, Any] = {
        "id": serializers.CharField(),
        "previous_state": serializers.CharField(required=False, allow_null=True),
        "new_state": serializers.CharField(required=False, allow_null=True),
        "version": serializers.IntegerField(required=False, allow_null=True),
    }
    if entity_serializer is not None and entity_key:
        fields[entity_key] = entity_serializer()
    fields["warnings"] = RuleWarningSerializer(many=True, required=False)
    cls = type(
        name,
        (serializers.Serializer,),
        {
            "__module__": __name__,
            "__doc__": "Transition response envelope plus the write-only ``warnings`` key.",
            **fields,
        },
    )
    _CACHE[name] = cls
    return cls


class AdrDeriveWriteResponseSerializer(serializers.Serializer):
    """201 write-mode receipt of ``POST /api/v1/adrs/derive-from-decision/``."""

    written = serializers.DictField(
        help_text=(
            "The persisted ADR receipt: id, status and the proposal block "
            "(state, is_proposal, supported, proposed_by, label, reason)."
        )
    )
    is_mock_fallback = serializers.BooleanField()
    warnings = RuleWarningSerializer(many=True, required=False)


class DerivedEntityReceiptSerializer(serializers.Serializer):
    """Receipt of one entity persisted by an AI derivation write seam."""

    id = serializers.UUIDField(help_text="Id of the persisted entity.")
    status = serializers.CharField(
        help_text="Workflow state the entity was actually written in."
    )
    trace_link_id = serializers.UUIDField(
        help_text="Id of the trace link created back to the source entity."
    )
    proposal = serializers.DictField(
        help_text=(
            "Proposal block read back from the workflow engine: state, "
            "is_proposal, supported, proposed_by, label, reason."
        )
    )


class AcceptedDraftWriteResponseSerializer(serializers.Serializer):
    """201 persistence receipt of accepted AI requirement drafts."""

    created = DerivedEntityReceiptSerializer(
        many=True,
        help_text="One receipt per accepted draft, in submission order.",
    )
    count = serializers.IntegerField(
        help_text="Number of requirements persisted in this batch."
    )
    proposal = serializers.DictField(
        help_text=(
            "The batch's shared proposal block read back from the workflow "
            "engine: state, is_proposal, supported, proposed_by, label, reason."
        )
    )
    warnings = RuleWarningSerializer(many=True, required=False)


class RequirementDeriveWriteResponseSerializer(serializers.Serializer):
    """201 response of the deterministic 'derive child requirement' action."""

    requirement = RequirementSerializer(
        help_text="The derived child Requirement, including its computed level."
    )
    trace_link_ids = serializers.ListField(
        child=serializers.UUIDField(),
        help_text=(
            "Ids of the TraceLinks created in the same transaction "
            "(decomposes parent->child, derives-from child->parent and "
            "allocated-to child->element)."
        ),
    )
    warnings = RuleWarningSerializer(many=True, required=False)


class RiskDeriveWriteResponseSerializer(serializers.Serializer):
    """201 write-mode receipt of ``POST /api/v1/architecture/{id}/derive-risks/``."""

    written = DerivedEntityReceiptSerializer(
        many=True,
        help_text="One receipt per persisted Risk draft.",
    )
    is_mock_fallback = serializers.BooleanField(
        help_text="Whether the preview being persisted came from the mock provider."
    )
    failed = serializers.ListField(
        child=serializers.DictField(),
        required=False,
        help_text=(
            "Per-draft rejections ({draft, error}); absent when every draft "
            "was persisted."
        ),
    )
    warnings = RuleWarningSerializer(many=True, required=False)


class AcceptanceCriterionValueSerializer(serializers.Serializer):
    """One structured acceptance criterion (normalized criteria-list item)."""

    text = serializers.CharField(help_text="Criterion text.")
    fulfilled = serializers.BooleanField(
        help_text="Whether the criterion is marked as fulfilled."
    )
    evidence_ref = serializers.CharField(
        required=False,
        allow_null=True,
        allow_blank=True,
        help_text="Optional evidence reference, or null.",
    )


class RequirementAcceptanceCriterionWriteResponseSerializer(serializers.Serializer):
    """200 response of ``PATCH /requirements/{id}/acceptance-criteria/{index}/``."""

    index = serializers.IntegerField(help_text="0-based index of the updated criterion.")
    criterion = AcceptanceCriterionValueSerializer(
        help_text="The updated criterion at `index`."
    )
    total = serializers.IntegerField(
        help_text="Total number of structured criteria on the requirement."
    )
    warnings = RuleWarningSerializer(many=True, required=False)


class GlossaryDeriveWriteResponseSerializer(serializers.Serializer):
    """201 write-mode receipt of ``POST /api/v1/glossary/derive/``."""

    written = serializers.ListField(
        child=serializers.DictField(),
        help_text=(
            "One persisted-term receipt per draft: id, term, status and the "
            "proposal block (state, is_proposal, supported, proposed_by, "
            "label, reason)."
        ),
    )
    is_mock_fallback = serializers.BooleanField()
    failed = serializers.ListField(
        child=serializers.DictField(),
        required=False,
        help_text="Per-draft rejections ({draft, error}); absent when empty.",
    )
    warnings = RuleWarningSerializer(many=True, required=False)


__all__ = [
    "AcceptedDraftWriteResponseSerializer",
    "AcceptanceCriterionValueSerializer",
    "AdrDeriveWriteResponseSerializer",
    "DerivedEntityReceiptSerializer",
    "GlossaryDeriveWriteResponseSerializer",
    "RequirementAcceptanceCriterionWriteResponseSerializer",
    "RequirementDeriveWriteResponseSerializer",
    "RiskDeriveWriteResponseSerializer",
    "RuleWarningSerializer",
    "transition_response_serializer",
    "write_response_serializer",
]
