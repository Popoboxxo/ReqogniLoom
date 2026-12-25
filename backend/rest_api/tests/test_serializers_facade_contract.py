"""Facade contract for ``rest_api.serializers`` (COMP-RA-002 DataSerializer).

``rest_api.serializers`` is a re-export facade: the serializer surface of
COMP-RA-002 is defined in five split modules and the facade only binds their
names into one import path. Most of the REST layer and its tests import from
the facade, so a name that disappears from it — or that starts pointing at a
copy instead of the defining object — breaks importers (or silently drops
``isinstance``/override behaviour) without any single serializer test noticing.

This module pins that contract:

* ``__all__`` is an exact snapshot of the 49 names the facade advertises,
  content **and** order.
* every advertised name is bound by the facade and is *the same object* as the
  attribute of the split module that defines it.
* the names that are bound but intentionally live outside ``__all__`` — the
  compatibility surface that existing code imports directly (``InvalidEnumValue``,
  ``_ERROR_MESSAGES``, ``IcdParameterSerializer``, …) —
  keep their binding and identity as well. ``COMPATIBILITY_SOURCES`` was derived
  by AST-scanning every ``from rest_api.serializers import …`` in ``backend/``;
  extend it when a new facade import appears outside ``__all__``.
* ``rest_api.serializers_diagram`` is deliberately **not** part of the facade.
  It is a sibling module (the Canvas/Mermaid DTOs of the Diagram surface) and
  imports its mixin directly from ``serializers_common``.

Pure import/identity contract — no database, no request, no schema.

leaf_id : COMP-RA-002
"""
from __future__ import annotations

import pytest

import rest_api.serializers as facade
from rest_api import (
    serializers_common,
    serializers_entity,
    serializers_governance,
    serializers_io,
    serializers_trace_baseline,
)

#: Exact snapshot of the facade's ``__all__`` — content and order.
FACADE_ALL: tuple[str, ...] = (
    "QUERYSET_OPTIMIZATIONS",
    "AdrSerializer",
    "ArchitectureElementSerializer",
    "ArtifactSerializer",
    "BaselineDeltaEntrySerializer",
    "BaselineDiffSerializer",
    "BaselineSerializer",
    "BaselineSummarySerializer",
    "CommentSerializer",
    "CsvImportCountsSerializer",
    "CsvImportItemCauseSerializer",
    "CsvImportItemSerializer",
    "CsvImportReportSerializer",
    "CsvImportRowErrorSerializer",
    "CustomFieldsSerializerMixin",
    "DiffItemSerializer",
    "DocumentSerializer",
    "FieldChangeSerializer",
    "GlossaryTermSerializer",
    "InvalidPageNumber",
    "InvalidPageSize",
    "IssueSerializer",
    "NotificationListResponseSerializer",
    "NotificationSerializer",
    "PresetAwareSerializerMixin",
    "RequirementSerializer",
    "RiskResetOverrideSerializer",
    "RiskSerializer",
    "StakeholderNeedSerializer",
    "TestPlanSerializer",
    "StandardPagination",
    "SuggestionSerializer",
    "SuggestionCaptureSerializer",
    "TestCaseSerializer",
    "TestRunResultBulkSerializer",
    "TestRunResultSerializer",
    "TestRunSerializer",
    "TraceLinkPagination",
    "TraceLinkSerializer",
    "UnknownFieldRejectionMixin",
    "UserProfileSerializer",
    "WorkflowDefinitionSerializer",
    "WorkspaceSerializer",
    "apply_queryset_optimizations",
    "build_error_response",
    "detect_lang",
    "extract_preset_tier",
    "get_error_message",
    "normalize_preset_blob",
)

#: The split modules the facade is allowed to re-export from.
SPLIT_MODULES = {
    "serializers_common": serializers_common,
    "serializers_entity": serializers_entity,
    "serializers_governance": serializers_governance,
    "serializers_io": serializers_io,
    "serializers_trace_baseline": serializers_trace_baseline,
}

#: Where each advertised name is defined.
FACADE_ALL_SOURCES: dict[str, str] = {
    "QUERYSET_OPTIMIZATIONS": "serializers_common",
    "AdrSerializer": "serializers_governance",
    "ArchitectureElementSerializer": "serializers_entity",
    "ArtifactSerializer": "serializers_entity",
    "BaselineDeltaEntrySerializer": "serializers_trace_baseline",
    "BaselineDiffSerializer": "serializers_trace_baseline",
    "BaselineSerializer": "serializers_trace_baseline",
    "BaselineSummarySerializer": "serializers_trace_baseline",
    "CommentSerializer": "serializers_io",
    "CsvImportCountsSerializer": "serializers_io",
    "CsvImportItemCauseSerializer": "serializers_io",
    "CsvImportItemSerializer": "serializers_io",
    "CsvImportReportSerializer": "serializers_io",
    "CsvImportRowErrorSerializer": "serializers_io",
    "CustomFieldsSerializerMixin": "serializers_common",
    "DiffItemSerializer": "serializers_trace_baseline",
    "DocumentSerializer": "serializers_governance",
    "FieldChangeSerializer": "serializers_trace_baseline",
    "GlossaryTermSerializer": "serializers_io",
    "InvalidPageNumber": "serializers_common",
    "InvalidPageSize": "serializers_common",
    "IssueSerializer": "serializers_governance",
    "NotificationListResponseSerializer": "serializers_io",
    "NotificationSerializer": "serializers_io",
    "PresetAwareSerializerMixin": "serializers_common",
    "RequirementSerializer": "serializers_entity",
    "RiskResetOverrideSerializer": "serializers_governance",
    "RiskSerializer": "serializers_governance",
    "StakeholderNeedSerializer": "serializers_entity",
    "TestPlanSerializer": "serializers_governance",
    "StandardPagination": "serializers_common",
    "SuggestionSerializer": "serializers_io",
    "SuggestionCaptureSerializer": "serializers_io",
    "TestCaseSerializer": "serializers_entity",
    "TestRunResultBulkSerializer": "serializers_governance",
    "TestRunResultSerializer": "serializers_governance",
    "TestRunSerializer": "serializers_governance",
    "TraceLinkPagination": "serializers_common",
    "TraceLinkSerializer": "serializers_trace_baseline",
    "UnknownFieldRejectionMixin": "serializers_common",
    "UserProfileSerializer": "serializers_io",
    "WorkflowDefinitionSerializer": "serializers_governance",
    "WorkspaceSerializer": "serializers_governance",
    "apply_queryset_optimizations": "serializers_common",
    "build_error_response": "serializers_common",
    "detect_lang": "serializers_common",
    "extract_preset_tier": "serializers_common",
    "get_error_message": "serializers_common",
    "normalize_preset_blob": "serializers_common",
}

#: Names bound by the facade but kept out of ``__all__``, yet imported by
#: existing code (compatibility surface). See the module docstring for how this
#: list was derived.
COMPATIBILITY_SOURCES: dict[str, str] = {
    "ArchitectureAllocationCoverageSerializer": "serializers_entity",
    "BaselineRollbackApplyRequestSerializer": "serializers_trace_baseline",
    "BaselineRollbackPreviewSerializer": "serializers_trace_baseline",
    "BaselineRollbackRequestResponseSerializer": "serializers_trace_baseline",
    "BaselineRollbackRequestSerializer": "serializers_trace_baseline",
    "BaselineRollbackResultSerializer": "serializers_trace_baseline",
    "BaselineTagsRequestSerializer": "serializers_trace_baseline",
    "BaselineTagsResponseSerializer": "serializers_trace_baseline",
    "BulkTransitionRequestSerializer": "serializers_governance",
    "BulkTransitionResponseSerializer": "serializers_governance",
    "BulkUpdateEntrySerializer": "serializers_governance",
    "BulkUpdateRequestSerializer": "serializers_governance",
    "BulkUpdateResponseSerializer": "serializers_governance",
    "ChangeRequestSerializer": "serializers_governance",
    "DocumentReadingCapabilitiesSerializer": "serializers_governance",
    "DocumentReadingChapterSerializer": "serializers_governance",
    "DocumentReadingFieldSerializer": "serializers_governance",
    "DocumentReadingLockedSerializer": "serializers_governance",
    "DocumentReadingProjectionSerializer": "serializers_governance",
    "DocumentReadingSerializer": "serializers_governance",
    "GoalSerializer": "serializers_governance",
    "IcdParameterSerializer": "serializers_io",
    "ImpactNodeSerializer": "serializers_trace_baseline",
    "InvalidEnumValue": "serializers_common",
    "MainGoalSerializer": "serializers_governance",
    "MilestoneBindBaselineSerializer": "serializers_governance",
    "MilestoneRecordAuditSerializer": "serializers_governance",
    "MilestoneSerializer": "serializers_governance",
    "NeedValidationCoverageResponseSerializer": "serializers_entity",
    "RequirementCoverageResponseSerializer": "serializers_entity",
    "ResolvedArtifactSerializer": "serializers_trace_baseline",
    "SanitizedCharField": "serializers_common",
    "SimilarRequirementSerializer": "serializers_trace_baseline",
    "SimilarTraceLinkSerializer": "serializers_trace_baseline",
    "TraceCyclesResponseSerializer": "serializers_trace_baseline",
    "TracePathSerializer": "serializers_trace_baseline",
    "UID_HELP_TEXT": "serializers_common",
    "WorkItemSerializer": "serializers_governance",
    "_ERROR_MESSAGES": "serializers_common",
    "reject_unknown_fields": "serializers_common",
}

EXPECTED_ALL_COUNT = 49


# ---------------------------------------------------------------------------
# __all__ snapshot
# ---------------------------------------------------------------------------
def test_dunder_all_is_the_pinned_snapshot() -> None:
    """``__all__`` must equal the documented 49-name list, including order."""
    assert facade.__all__ == list(FACADE_ALL), (
        "rest_api.serializers.__all__ drifted from the pinned facade snapshot; "
        "update FACADE_ALL deliberately (and the importer contract) instead of "
        f"reordering/removing names ad hoc. Actual: {facade.__all__!r}"
    )
    assert len(facade.__all__) == EXPECTED_ALL_COUNT
    assert len(set(facade.__all__)) == EXPECTED_ALL_COUNT, (
        f"__all__ contains duplicates: {facade.__all__!r}"
    )
    assert all(isinstance(name, str) and name for name in facade.__all__)


def test_snapshot_and_source_map_agree() -> None:
    """The snapshot and the name->module map are two constants; keep them in step."""
    assert list(FACADE_ALL_SOURCES) == list(FACADE_ALL), (
        "FACADE_ALL_SOURCES must cover exactly the snapshot names, in the same "
        "order; missing="
        f"{sorted(set(FACADE_ALL) - set(FACADE_ALL_SOURCES))} "
        f"extra={sorted(set(FACADE_ALL_SOURCES) - set(FACADE_ALL))}"
    )


def test_source_maps_only_reference_the_documented_split_modules() -> None:
    """The facade re-exports from exactly these five modules — nothing else."""
    assert set(SPLIT_MODULES) == {
        "serializers_common",
        "serializers_entity",
        "serializers_governance",
        "serializers_io",
        "serializers_trace_baseline",
    }
    unknown = {
        name: module
        for name, module in {**FACADE_ALL_SOURCES, **COMPATIBILITY_SOURCES}.items()
        if module not in SPLIT_MODULES
    }
    assert not unknown, f"source map references unknown split modules: {unknown!r}"


# ---------------------------------------------------------------------------
# __all__ identity: advertised name -> defining object
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("name", "module_name"),
    list(FACADE_ALL_SOURCES.items()),
    ids=list(FACADE_ALL_SOURCES),
)
def test_advertised_name_resolves_to_its_defining_object(name: str, module_name: str) -> None:
    """Each advertised name must be the defining module's object, not a copy."""
    module = SPLIT_MODULES[module_name]
    assert hasattr(module, name), (
        f"{module_name}.{name} is missing although the facade advertises it in __all__"
    )
    assert hasattr(facade, name), (
        f"rest_api.serializers.__all__ advertises {name!r} but the facade does not bind it"
    )
    assert getattr(facade, name) is getattr(module, name), (
        f"rest_api.serializers.{name} is not {module_name}.{name}; the facade must "
        "re-export the defining object (a copy breaks isinstance checks, subclass "
        "hooks and monkeypatched overrides)"
    )


# ---------------------------------------------------------------------------
# compatibility surface outside __all__
# ---------------------------------------------------------------------------
def test_compatibility_names_are_not_advertised() -> None:
    """The compatibility names are supported but must stay out of ``__all__``."""
    overlap = sorted(set(COMPATIBILITY_SOURCES) & set(FACADE_ALL))
    assert not overlap, (
        f"{overlap} are both advertised in __all__ and tracked as an out-of-band "
        "compatibility name; drop them from COMPATIBILITY_SOURCES"
    )


@pytest.mark.parametrize(
    ("name", "module_name"),
    list(COMPATIBILITY_SOURCES.items()),
    ids=list(COMPATIBILITY_SOURCES),
)
def test_compatibility_name_is_bound_and_keeps_its_identity(name: str, module_name: str) -> None:
    """Out-of-band imports keep working and stay identical to the defining object."""
    module = SPLIT_MODULES[module_name]
    assert hasattr(module, name), (
        f"{module_name}.{name} is missing although existing code imports it through "
        "the facade — either restore the definition or stop importing it there"
    )
    assert hasattr(facade, name), (
        f"existing code does `from rest_api.serializers import {name}` but the facade "
        "no longer binds it"
    )
    assert getattr(facade, name) is getattr(module, name), (
        f"rest_api.serializers.{name} is not {module_name}.{name}; the facade must "
        "re-export the defining object"
    )


# ---------------------------------------------------------------------------
# serializers_diagram is a sibling module, not a facade member
# ---------------------------------------------------------------------------
def test_diagram_serializers_are_not_part_of_the_facade() -> None:
    """``serializers_diagram`` stays outside the facade and shares the mixin identity."""
    # Importing the sibling module first makes the point explicit: registering a
    # submodule attaches it to the *package* (``rest_api``), never to the facade
    # module, so the facade namespace stays diagram-free either way.
    from rest_api import serializers_diagram

    assert not hasattr(facade, "serializers_diagram"), (
        "rest_api.serializers must not re-export the diagram serializers module; "
        "serializers_diagram is a sibling module and is not part of the facade"
    )
    assert "serializers_diagram" not in facade.__all__

    diagram_mixin = serializers_diagram.UnknownFieldRejectionMixin
    defining_mixin = serializers_common.UnknownFieldRejectionMixin
    assert diagram_mixin is defining_mixin, (
        "serializers_diagram must import UnknownFieldRejectionMixin from "
        "serializers_common (its defining module), not through the facade"
    )
    assert diagram_mixin is facade.UnknownFieldRejectionMixin, (
        "the mixin reached through serializers_diagram and through the facade must be "
        "the same object, otherwise isinstance checks across the two import paths diverge"
    )
